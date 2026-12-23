import argparse
import csv
import ctypes
import errno
import logging
import os
import re
import stat
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass
from fnmatch import fnmatchcase
from datetime import date
from pathlib import Path
from typing import TextIO

LOG = logging.getLogger(__name__)
RENAME_EXCL = 0x00000004  # macOS: sys/stdio.h
DEFAULT_SUB_DIRECTORY_PATTERN = "Photos iCloud Lot*"
MONTHS = {
    month: number
    for number, month in enumerate(
        "January February March April May June July August September October November December".split(),
        start=1,
    )
}
EXPORT_DATE = re.compile(
    r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) "
    r"(?P<month>[A-Za-z]+) (?P<day>[0-9]{1,2}),\s*(?P<year>[0-9]{4}) "
    r"(?:0?[1-9]|1[0-2]):[0-5][0-9] (?:AM|PM) GMT"
)
CSV_FIELD = r'(?:[^",\r\n]*|"(?:[^"]|"")*")'
CSV_RECORD = re.compile(rf"{CSV_FIELD}(?:,{CSV_FIELD})*(?:\r\n|\r|\n)?")


def parse_date(value: str) -> str:
    match = EXPORT_DATE.fullmatch(value.strip())
    if match is None or match["month"] not in MONTHS:
        raise ValueError(f"format de date invalide : {value!r} (date anglaise GMT attendue)")
    try:
        return date(
            int(match["year"]), MONTHS[match["month"]], int(match["day"])
        ).isoformat()
    except ValueError as error:
        raise ValueError(f"date invalide : {value!r}") from error


def is_basename(name: str) -> bool:
    return (
        bool(name) and name not in {".", ".."}
        and "/" not in name and "\\" not in name and "\0" not in name
        and not (len(name) > 1 and name[1] == ":" and name[0].isascii() and name[0].isalpha())
    )


def csv_rows(stream: TextIO) -> Iterator[tuple[int, list[str]]]:
    record_lines: list[str] = []

    def track_lines():
        for line in stream:
            record_lines.append(line)
            yield line

    reader = csv.reader(track_lines(), strict=True)
    previous_limit = csv.field_size_limit(sys.maxsize)
    try:
        for row in reader:
            record = "".join(record_lines)
            if '"' in record and not CSV_RECORD.fullmatch(record):
                raise ValueError(f"ligne {reader.line_num} : guillemets CSV mal placés")
            record_lines.clear()
            yield reader.line_num, row
    finally:
        csv.field_size_limit(previous_limit)


def read_csv(
    path: Path, name_column: str, date_column: str, deleted_column: str = "deleted",
) -> tuple[dict[str, str], list[str]]:
    """Renvoie les dates des fichiers à renommer et les noms marqués comme supprimés."""
    dates: dict[str, str] = {}
    deleted: list[str] = []
    seen: set[str] = set()
    with path.open(encoding="utf-8-sig", newline="") as stream, closing(csv_rows(stream)) as rows:
        _, headers = next(rows, (0, []))
        required_columns = (name_column, date_column, deleted_column)
        missing_columns = [repr(column) for column in required_columns if column not in headers]
        if missing_columns:
            raise ValueError(f"colonnes obligatoires absentes de l'en-tête : {', '.join(missing_columns)}")
        for column in required_columns:
            if headers.count(column) > 1:
                raise ValueError(f"colonne {column!r} en double dans l'en-tête")
        LOG.info("Colonnes CSV vérifiées : %r, %r et %r", name_column, date_column, deleted_column)
        name_index = headers.index(name_column)
        date_index = headers.index(date_column)
        deleted_index = headers.index(deleted_column)
        field_count = len(headers)
        for line, row in rows:
            if not row:
                continue
            if len(row) != field_count:
                raise ValueError(f"ligne {line} : nombre de champs incorrect")
            name = row[name_index]
            if not is_basename(name):
                raise ValueError(f"ligne {line} : nom de fichier invalide : {name!r}")
            if name in seen:
                raise ValueError(f"ligne {line} : nom en double : {name!r}")
            seen.add(name)
            deleted_value = row[deleted_index].strip().casefold()
            if deleted_value == "yes":
                deleted.append(name)
                continue
            if deleted_value != "no":
                raise ValueError(
                    f"ligne {line}, fichier {name!r} : valeur {row[deleted_index]!r} invalide "
                    f"dans la colonne {deleted_column!r} (yes ou no attendu)"
                )
            try:
                dates[name] = parse_date(row[date_index])
            except ValueError as error:
                raise ValueError(f"ligne {line}, fichier {name!r} : {error}") from error
    return dates, deleted


AT_FDCWD = -100  # Linux: fcntl.h
RENAME_NOREPLACE = 1  # Linux: linux/fs.h
BLOCKING_ERRORS = (
    "Impossible d'examiner",
    "Destination non vérifiable",
    "Accès en écriture refusé au fichier",
    "Fichier absent du CSV",
    "Fichier CSV introuvable",
    "Accès en lecture refusé au fichier CSV",
    "CSV invalide",
    "Droits insuffisants sur le répertoire",
    "Inventaire impossible",
    "Sous-répertoire non parcourable",
    "Répertoire de déplacement invalide",
    "Répertoire de déplacement sur un autre système de fichiers",
    "Répertoire de déplacement identique au répertoire source",
    "Destination déjà présente dans le répertoire de déplacement",
    "Nom final en double dans le répertoire de déplacement",
)


def _load_libc() -> ctypes.CDLL | None:
    try:
        return ctypes.CDLL(None, use_errno=True)
    except OSError:
        return None


def _load_exclusive_rename(libc: ctypes.CDLL | None) -> Callable[[bytes, bytes], int] | None:
    if sys.platform == "darwin":
        rename = getattr(libc, "renamex_np", None)
        if rename is None:
            return None
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        return lambda source, destination: rename(source, destination, RENAME_EXCL)
    if sys.platform.startswith("linux"):
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            return None
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        return lambda source, destination: rename(AT_FDCWD, source, AT_FDCWD, destination, RENAME_NOREPLACE)
    return None


_LIBC = _load_libc()
_EXCLUSIVE_RENAME = _load_exclusive_rename(_LIBC)


def rename_without_overwrite(source: str, destination: str) -> None:
    if _EXCLUSIVE_RENAME is None:
        raise OSError(errno.ENOTSUP, "renommage sans écrasement indisponible sur ce système")
    if _EXCLUSIVE_RENAME(os.fsencode(source), os.fsencode(destination)) != 0:
        error_code = ctypes.get_errno()
        raise OSError(error_code, os.strerror(error_code), source, None, destination)


def report_error(
    errors: dict[str, list[str]], kind: str, name: str, detail: str = "", *, separator: str = " : ",
) -> None:
    errors.setdefault(kind, []).append(name)
    LOG.error("%s%s%r%s", kind, separator, name, detail)


def file_identity(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_dev, info.st_ino, info.st_ctime_ns


def plan_renames(
    directory: str, csv_name: str, remaining_dates: dict[str, str], errors: dict[str, list[str]],
    deleted: frozenset[str] = frozenset(), label: str = "", move_to: str | None = None,
) -> tuple[list[tuple[str, str, tuple[int, int, int]]], int]:
    """Prépare les renommages sans modifier le répertoire et conserve les entrées non appariées.

    ``label`` préfixe les noms signalés (chemin relatif depuis la racine en mode massif).
    ``move_to`` désigne le répertoire de déplacement, où l'absence de destination est contrôlée.
    """
    planned: list[tuple[str, str, tuple[int, int, int]]] = []
    files_found = 0
    debug = LOG.isEnabledFor(logging.DEBUG)
    target = directory if move_to is None else move_to
    collision_kind = (
        "Destination déjà présente" if move_to is None
        else "Destination déjà présente dans le répertoire de déplacement"
    )
    with os.scandir(directory) as entries:
        for entry in entries:
            name = entry.name
            shown = label + name
            if debug:
                LOG.debug("Examen de %r", shown)
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                files_found += 1
                if name == csv_name:
                    if remaining_dates.pop(name, None) is not None:
                        report_error(errors, "Renommage du CSV interdit", shown)
                    continue
                if name in deleted:
                    if debug:
                        LOG.debug("Fichier marqué supprimé dans le CSV, non renommé : %r", shown)
                    continue
                prefix = remaining_dates.pop(name, None)
                if prefix is None:
                    report_error(errors, "Fichier absent du CSV", shown)
                    continue
                source_stat = os.lstat(entry.path)
                if not stat.S_ISREG(source_stat.st_mode):
                    raise OSError(errno.ESTALE, "fichier modifié pendant la vérification")
            except OSError as error:
                remaining_dates.pop(name, None)
                report_error(errors, "Impossible d'examiner", shown, f" : {error}", separator=" ")
                continue

            if not os.access(entry.path, os.W_OK):
                report_error(errors, "Accès en écriture refusé au fichier", shown)
                continue

            destination = f"{prefix}_{name}"
            shown_destination = label + destination if move_to is None else os.path.join(move_to, destination)
            try:
                os.lstat(os.path.join(target, destination))
            except FileNotFoundError:
                planned.append((name, destination, file_identity(source_stat)))
                continue
            except OSError as error:
                errors.setdefault("Destination non vérifiable", []).append(shown)
                LOG.error("Impossible de vérifier la destination %r : %s", shown_destination, error)
            else:
                report_error(errors, collision_kind, shown, f" -> {shown_destination!r}")
    return planned, files_found


class FatalCheck(Exception):
    """Contrôle bloquant d'un répertoire : CSV, droits ou inventaire."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass
class DirectoryPlan:
    path: str
    label: str
    planned: list[tuple[str, str, tuple[int, int, int]]]
    files_found: int
    csv_count: int
    deleted: list[str]
    target: str


def prepare_directory(
    directory: Path, label: str, csv_name: str, columns: tuple[str, str, str], errors: dict[str, list[str]],
    move_to: tuple[str, os.stat_result] | None = None,
) -> DirectoryPlan:
    """Contrôle un répertoire contenant les fichiers et leur CSV, sans rien modifier."""
    csv_path = directory / csv_name
    LOG.info("Lecture du CSV : %s", csv_path)
    try:
        csv_stat = csv_path.lstat()
        if not stat.S_ISREG(csv_stat.st_mode):
            raise ValueError("le CSV doit être un fichier ordinaire du répertoire")
        remaining_dates, deleted = read_csv(csv_path, *columns)
    except FileNotFoundError:
        raise FatalCheck("Fichier CSV introuvable", f"Fichier CSV introuvable : {csv_path}") from None
    except PermissionError:
        raise FatalCheck(
            "Accès en lecture refusé au fichier CSV", f"Accès en lecture refusé au fichier CSV : {csv_path}",
        ) from None
    except (OSError, ValueError, csv.Error) as error:
        raise FatalCheck("CSV invalide", f"Impossible de lire le CSV {csv_path} : {error}") from None

    directory_path = os.fspath(directory)
    if not os.access(directory_path, os.W_OK | os.X_OK):
        raise FatalCheck(
            "Droits insuffisants sur le répertoire",
            f"Droits d'écriture ou de traversée insuffisants sur le répertoire : {directory}",
        )

    target = None
    if move_to is not None:
        target, target_stat = move_to
        shown_directory = label or directory_path
        directory_stat = os.stat(directory_path)
        if os.path.samestat(directory_stat, target_stat):
            report_error(errors, "Répertoire de déplacement identique au répertoire source", shown_directory)
        elif directory_stat.st_dev != target_stat.st_dev:
            report_error(errors, "Répertoire de déplacement sur un autre système de fichiers", shown_directory)

    csv_count = len(remaining_dates)
    LOG.info("Inventaire du répertoire : %s (%d lignes CSV)", directory, csv_count)
    try:
        planned, files_found = plan_renames(
            directory_path, csv_name, remaining_dates, errors, frozenset(deleted), label, target,
        )
    except OSError as error:
        raise FatalCheck("Inventaire impossible", f"Inventaire impossible : {error}") from None
    for name in sorted(remaining_dates):
        report_error(errors, "Fichier du CSV sans fichier ordinaire correspondant", label + name)
    return DirectoryPlan(
        directory_path, label, planned, files_found, csv_count, [label + name for name in deleted],
        directory_path if target is None else target,
    )


def find_photo_directories(
    root: Path, pattern: str, photos_name: str, errors: dict[str, list[str]],
) -> tuple[list[tuple[Path, str]], int]:
    """Repère les répertoires N+2 (racine/<motif>/<photos_name>) et signale les écarts.

    Lève ``OSError`` si la racine elle-même ne peut pas être parcourue.
    """
    matching: list[str] = []
    with os.scandir(root) as entries:
        for entry in entries:
            try:
                is_directory = entry.is_dir(follow_symlinks=False)
            except OSError as error:
                report_error(errors, "Sous-répertoire non parcourable", entry.name + "/", f" : {error}")
                continue
            if not is_directory:
                continue
            if fnmatchcase(entry.name, pattern):
                matching.append(entry.name)
            else:
                report_error(errors, f"Sous-répertoire non conforme au motif {pattern!r}", entry.name + "/")

    targets: list[tuple[Path, str]] = []
    for level1 in sorted(matching):
        found = False
        try:
            with os.scandir(root / level1) as entries:
                for entry in entries:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.name == photos_name:
                        found = True
                    else:
                        report_error(
                            errors, f"Sous-répertoire autre que {photos_name!r}", f"{level1}/{entry.name}/",
                        )
        except OSError as error:
            report_error(errors, "Sous-répertoire non parcourable", level1 + "/", f" : {error}")
            continue
        if found:
            targets.append((root / level1 / photos_name, f"{level1}/{photos_name}/"))
        else:
            report_error(errors, f"Répertoire {photos_name!r} absent", level1 + "/")
    return targets, len(matching)


def print_error_table(errors: dict[str, list[str]]) -> None:
    rows = [(kind, str(len(names)), [repr(name) for name in sorted(names)]) for kind, names in errors.items()]
    header = "Type d'erreur"
    kind_width = max(len(header), *(len(kind) for kind, _, _ in rows))
    count_width = max(len("Nombre"), *(len(count) for _, count, _ in rows))
    lines = [
        f"{header:<{kind_width}} | {'Nombre':>{count_width}} | Fichiers",
        f"{'-' * kind_width}-+-{'-' * count_width}-+-{'-' * 8}",
    ]
    for kind, count, names in rows:
        lines.append(f"{kind:<{kind_width}} | {count:>{count_width}} | {names[0]}")
        lines.extend(f"{'':<{kind_width}} | {'':>{count_width}} | {name}" for name in names[1:])
    print("\n".join(lines), file=sys.stderr)


def print_deleted_files(deleted: list[str]) -> None:
    lines = [f"Fichiers marqués comme 'supprimé' DONC non renommés : {len(deleted)}"]
    if deleted and LOG.isEnabledFor(logging.DEBUG):
        lines.append("Liste des fichiers marqués comme 'supprimé' :")
        lines.extend(f"  {name!r}" for name in sorted(deleted))
    print("\n".join(lines), file=sys.stderr)


def run(
    directory: Path, csv_name: str, name_column: str, date_column: str, *,
    dry_run: bool, deleted_column: str = "deleted",
    sub_directory_pattern: str | None = None, photos_directory: str = "Photos",
    directory_to_move: Path | None = None,
) -> int:
    if not is_basename(csv_name):
        LOG.error("--csv attend un nom de fichier, sans chemin.")
        return 1
    if len({name_column, date_column, deleted_column}) != 3:
        LOG.error("Les colonnes du nom, de la date et de suppression doivent être distinctes.")
        return 1

    massive = sub_directory_pattern is not None
    LOG.info(
        "Vérification préalable%s%s", " en mode massif" if massive else "", " (DRY-RUN)" if dry_run else "",
    )
    if _EXCLUSIVE_RENAME is None:
        LOG.error("Système non pris en charge : renommage sans écrasement indisponible (macOS ou Linux requis).")
        return 1

    columns = (name_column, date_column, deleted_column)
    errors: dict[str, list[str]] = {}
    plans: list[DirectoryPlan] = []
    move_to = None
    if directory_to_move is not None:
        move_path = os.fspath(directory_to_move)
        LOG.info("Contrôle du répertoire de déplacement : %s", move_path)
        try:
            move_stat = os.stat(move_path)
            if not stat.S_ISDIR(move_stat.st_mode):
                raise NotADirectoryError(errno.ENOTDIR, "n'est pas un répertoire")
            if not os.access(move_path, os.W_OK | os.X_OK):
                raise PermissionError(errno.EACCES, "droits d'écriture ou de traversée insuffisants")
        except OSError as error:
            report_error(errors, "Répertoire de déplacement invalide", move_path, f" : {error.strerror}")
        else:
            move_to = (move_path, move_stat)
    if not massive:
        try:
            plans.append(prepare_directory(directory, "", csv_name, columns, errors, move_to))
        except FatalCheck as failure:
            LOG.error("%s", failure.message)
            return 1
    else:
        LOG.info("Recherche des répertoires %r dans %s (motif %r)", photos_directory, directory, sub_directory_pattern)
        try:
            targets, matching_count = find_photo_directories(
                directory, sub_directory_pattern, photos_directory, errors,
            )
        except OSError as error:
            LOG.error("Répertoire de travail non parcourable : %s : %s", directory, error)
            return 1
        for path, label in targets:
            try:
                plans.append(prepare_directory(path, label, csv_name, columns, errors, move_to))
            except FatalCheck as failure:
                report_error(errors, failure.kind, label, f" : {failure.message}")

    if move_to is not None:
        sources_by_destination: dict[str, list[str]] = {}
        for plan in plans:
            for source, destination, _ in plan.planned:
                sources_by_destination.setdefault(destination, []).append(plan.label + source)
        for destination, sources in sources_by_destination.items():
            if len(sources) > 1:
                for source in sources:
                    report_error(
                        errors, "Nom final en double dans le répertoire de déplacement", source,
                        f" -> {destination!r}",
                    )

    planned_count = sum(len(plan.planned) for plan in plans)
    deleted = [name for plan in plans for name in plan.deleted]
    blocking = sum(len(errors.get(kind, ())) for kind in BLOCKING_ERRORS)
    non_blocking = sum(map(len, errors.values())) - blocking
    column_names = f"{name_column!r}, {date_column!r} et {deleted_column!r}"
    where = f"les répertoires {photos_directory!r}" if massive else "le répertoire"
    if massive:
        scope = (
            f"  Mode massif : {matching_count} sous-répertoire(s) conforme(s) au motif "
            f"{sub_directory_pattern!r}, {len(targets)} répertoire(s) {photos_directory!r} trouvé(s), "
            f"{len(plans)} contrôlé(s) sans erreur bloquante de CSV ou de droits\n"
            f"  CSV : {csv_name!r} attendu dans chaque répertoire {photos_directory!r}, colonnes {column_names}\n"
        )
    else:
        scope = (
            f"  CSV : présent dans le répertoire, lisible, colonnes {column_names} présentes\n"
            "  Répertoire : accessible en écriture\n"
        )
    if directory_to_move is not None:
        scope += f"  Déplacement des fichiers renommés vers : {os.fspath(directory_to_move)}\n"
    print(
        "Vérification préalable :\n"
        + scope
        + f"  Fichiers ordinaires trouvés dans {where} (CSV inclus) : "
        f"{sum(plan.files_found for plan in plans)}\n"
        f"  Fichiers à renommer selon le CSV : {sum(plan.csv_count for plan in plans)}\n"
        f"  Fichiers marqués supprimés dans le CSV (non renommés) : {len(deleted)}\n"
        f"  Fichiers prêts à être renommés : {planned_count}\n"
        f"  Erreurs bloquantes : {blocking} ; erreurs non bloquantes : {non_blocking}",
        file=sys.stderr,
    )
    if blocking:
        print("Vérification préalable en échec : aucun renommage lancé.", file=sys.stderr)
        print_error_table(errors)
        return 1

    confirmed = True
    confirmation_error = False
    if planned_count and not dry_run:
        print("Lancer le renommage ? [o/N]", file=sys.stderr, flush=True)
        try:
            confirmed = input().strip().casefold() in {"o", "oui"}
        except (EOFError, KeyboardInterrupt):
            LOG.error("Confirmation indisponible : aucun fichier renommé.")
            confirmed = False
            confirmation_error = True
        if not confirmed and not confirmation_error:
            print("Renommage annulé : aucun fichier modifié.", file=sys.stderr)

    processed = 0
    rename_errors = 0
    log_renames = LOG.isEnabledFor(logging.DEBUG)
    for plan in plans if confirmed else ():
        for source, destination, identity in plan.planned:
            shown_source = plan.label + source
            shown_destination = (
                plan.label + destination if move_to is None else os.path.join(plan.target, destination)
            )
            if dry_run:
                if log_renames:
                    LOG.debug("DRY-RUN : le fichier %r doit être renommé en %r", shown_source, shown_destination)
                processed += 1
                continue
            try:
                source_path = os.path.join(plan.path, source)
                current = os.lstat(source_path)
                if not stat.S_ISREG(current.st_mode) or file_identity(current) != identity:
                    report_error(errors, "Source modifiée depuis la vérification", shown_source)
                    rename_errors += 1
                    continue
                rename_without_overwrite(source_path, os.path.join(plan.target, destination))
            except OSError as error:
                errors.setdefault("Renommage impossible", []).append(shown_source)
                LOG.error("Renommage impossible : %r -> %r : %s", shown_source, shown_destination, error)
                rename_errors += 1
                continue
            if log_renames:
                LOG.debug("Renommé : %r -> %r", shown_source, shown_destination)
            processed += 1

    moved = " et déplacé(s)" if move_to is not None else ""
    action = f"fichier(s) à renommer{moved} (DRY-RUN)" if dry_run else f"fichier(s) renommé(s){moved}"
    print(
        f"Bilan final : {processed} {action} ; {rename_errors} fichier(s) en erreur de renommage.",
        file=sys.stderr,
    )
    if errors:
        print_error_table(errors)
    print_deleted_files(deleted)
    return int(bool(errors or confirmation_error))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        add_help=False,
        description=(
            "Renomme en lot les fichiers sur place, sans changer leur extension. "
            "La date de création du CSV devient un préfixe AAAA-MM-JJ_."
        ),
        epilog=(
            "Par défaut, l'outil fonctionne en simulation (DRY-RUN) et ne modifie aucun fichier. "
            "Avec --yolo, répondre « o » ou « oui » après le bilan préalable pour lancer le renommage."
        ),
    )
    parser.add_argument("-h", "--help", action="help", help="affiche cette aide et quitte")
    parser.add_argument("--directory", required=True, metavar="RÉPERTOIRE", help="répertoire à traiter")
    parser.add_argument(
        "--csv", default="Photo Details.csv", metavar="FICHIER",
        help="nom du CSV dans ce répertoire, sans chemin (défaut : %(default)s)",
    )
    parser.add_argument(
        "--csv-name-column", default="imgName", metavar="COLONNE",
        help="colonne du nom de fichier actuel (défaut : %(default)s)",
    )
    parser.add_argument(
        "--csv-date-column", default="originalCreationDate", metavar="COLONNE",
        help="colonne de la date de création (défaut : %(default)s)",
    )
    parser.add_argument(
        "--csv-deleted-column", default="deleted", metavar="COLONNE",
        help="colonne indiquant un fichier supprimé, yes ou no ; les fichiers à yes ne sont pas renommés "
        "(défaut : %(default)s)",
    )
    parser.add_argument(
        "--massive", action="store_true",
        help="mode massif : traite chaque répertoire RÉPERTOIRE/<motif>/<Photos>",
    )
    parser.add_argument(
        "--sub-directory-pattern", metavar="MOTIF",
        help="motif des sous-répertoires de 1er niveau en mode massif (*, ?, [...]) "
        f"(défaut : {DEFAULT_SUB_DIRECTORY_PATTERN!r})",
    )
    parser.add_argument(
        "--photos-directory", default="Photos", metavar="NOM",
        help="nom du sous-répertoire de 2e niveau en mode massif (défaut : %(default)s)",
    )
    parser.add_argument(
        "--directory-to-move", metavar="RÉPERTOIRE",
        help="facultatif : déplace les fichiers renommés dans ce répertoire existant, sur le même disque "
        "(sans copie) ; le déplacement n'a lieu que si ce paramètre est renseigné, sinon le renommage "
        "se fait sur place",
    )
    parser.add_argument(
        "--yolo", action="store_true",
        help="mode réel : renomme les fichiers après confirmation (sans cette option : simulation)",
    )
    parser.add_argument(
        "--log-level", choices=("DEBUG", "INFO", "WARN", "ERROR"), default="INFO",
        help="niveau minimal des journaux (défaut : %(default)s)",
    )
    args = parser.parse_args(argv)
    if not args.directory:
        parser.error("--directory ne peut pas être vide")
    if args.directory_to_move == "":
        parser.error("--directory-to-move ne peut pas être vide")
    if args.massive:
        if args.sub_directory_pattern is None:
            args.sub_directory_pattern = DEFAULT_SUB_DIRECTORY_PATTERN
        if not args.sub_directory_pattern or "/" in args.sub_directory_pattern:
            parser.error("--sub-directory-pattern doit être non vide, sans '/'")
        if not is_basename(args.photos_directory):
            parser.error("--photos-directory attend un nom de répertoire, sans chemin")
    elif args.sub_directory_pattern is not None:
        parser.error("--sub-directory-pattern n'est utilisable qu'avec --massive")
    logging.addLevelName(logging.WARNING, "WARN")
    logging.basicConfig(level=args.log_level, format="%(levelname)s: %(message)s")
    return run(
        Path(args.directory), args.csv, args.csv_name_column, args.csv_date_column,
        dry_run=not args.yolo, deleted_column=args.csv_deleted_column,
        sub_directory_pattern=args.sub_directory_pattern if args.massive else None,
        photos_directory=args.photos_directory,
        directory_to_move=None if args.directory_to_move is None else Path(args.directory_to_move),
    )


if __name__ == "__main__":
    raise SystemExit(main())
