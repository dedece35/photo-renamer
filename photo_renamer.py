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
from datetime import date
from pathlib import Path
from typing import TextIO

LOG = logging.getLogger(__name__)
RENAME_EXCL = 0x00000004  # macOS: sys/stdio.h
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
    deleted: frozenset[str] = frozenset(),
) -> tuple[list[tuple[str, str, tuple[int, int, int]]], int]:
    """Prépare les renommages sans modifier le répertoire et conserve les entrées non appariées."""
    planned: list[tuple[str, str, tuple[int, int, int]]] = []
    files_found = 0
    debug = LOG.isEnabledFor(logging.DEBUG)
    with os.scandir(directory) as entries:
        for entry in entries:
            name = entry.name
            if debug:
                LOG.debug("Examen de %r", name)
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                files_found += 1
                if name == csv_name:
                    if remaining_dates.pop(name, None) is not None:
                        report_error(errors, "Renommage du CSV interdit", name)
                    continue
                if name in deleted:
                    if debug:
                        LOG.debug("Fichier marqué supprimé dans le CSV, non renommé : %r", name)
                    continue
                prefix = remaining_dates.pop(name, None)
                if prefix is None:
                    report_error(errors, "Fichier absent du CSV", name)
                    continue
                source_stat = os.lstat(entry.path)
                if not stat.S_ISREG(source_stat.st_mode):
                    raise OSError(errno.ESTALE, "fichier modifié pendant la vérification")
            except OSError as error:
                remaining_dates.pop(name, None)
                report_error(errors, "Impossible d'examiner", name, f" : {error}", separator=" ")
                continue

            if not os.access(entry.path, os.W_OK):
                report_error(errors, "Accès en écriture refusé au fichier", name)
                continue

            destination = f"{prefix}_{name}"
            try:
                os.lstat(os.path.join(directory, destination))
            except FileNotFoundError:
                planned.append((name, destination, file_identity(source_stat)))
                continue
            except OSError as error:
                errors.setdefault("Destination non vérifiable", []).append(name)
                LOG.error("Impossible de vérifier la destination %r : %s", destination, error)
            else:
                report_error(errors, "Destination déjà présente", name, f" -> {destination!r}")
    return planned, files_found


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
    lines = [f"Fichiers supprimés DONC non renommés : {len(deleted)}"]
    lines.extend(f"  {name!r}" for name in sorted(deleted))
    print("\n".join(lines), file=sys.stderr)


def run(
    directory: Path, csv_name: str, name_column: str, date_column: str, *,
    dry_run: bool, deleted_column: str = "deleted",
) -> int:
    if not is_basename(csv_name):
        LOG.error("--csv attend un nom de fichier, sans chemin.")
        return 1
    if len({name_column, date_column, deleted_column}) != 3:
        LOG.error("Les colonnes du nom, de la date et de suppression doivent être distinctes.")
        return 1

    LOG.info("Vérification préalable%s", " (DRY-RUN)" if dry_run else "")
    if _EXCLUSIVE_RENAME is None:
        LOG.error("Système non pris en charge : renommage sans écrasement indisponible (macOS ou Linux requis).")
        return 1

    csv_path = directory / csv_name
    LOG.info("Lecture du CSV : %s", csv_path)
    try:
        csv_stat = csv_path.lstat()
        if not stat.S_ISREG(csv_stat.st_mode):
            raise ValueError("le CSV doit être un fichier ordinaire du répertoire")
        remaining_dates, deleted = read_csv(csv_path, name_column, date_column, deleted_column)
    except FileNotFoundError:
        LOG.error("Fichier CSV introuvable : %s", csv_path)
        return 1
    except PermissionError:
        LOG.error("Accès en lecture refusé au fichier CSV : %s", csv_path)
        return 1
    except (OSError, ValueError, csv.Error) as error:
        LOG.error("Impossible de lire le CSV %s : %s", csv_path, error)
        return 1

    directory_path = os.fspath(directory)
    if not os.access(directory_path, os.W_OK | os.X_OK):
        LOG.error("Droits d'écriture ou de traversée insuffisants sur le répertoire : %s", directory)
        return 1

    csv_count = len(remaining_dates)
    LOG.info("Inventaire du répertoire : %s (%d lignes CSV)", directory, csv_count)
    errors: dict[str, list[str]] = {}
    try:
        planned, files_found = plan_renames(
            directory_path, csv_name, remaining_dates, errors, frozenset(deleted),
        )
    except OSError as error:
        LOG.error("Inventaire impossible : %s", error)
        return 1
    for name in sorted(remaining_dates):
        report_error(errors, "Fichier du CSV sans fichier ordinaire correspondant", name)

    blocking = sum(len(errors.get(kind, ())) for kind in BLOCKING_ERRORS)
    non_blocking = sum(map(len, errors.values())) - blocking
    print(
        "Vérification préalable :\n"
        f"  CSV : présent dans le répertoire, lisible, colonnes {name_column!r}, {date_column!r} "
        f"et {deleted_column!r} présentes\n"
        "  Répertoire : accessible en écriture\n"
        f"  Fichiers ordinaires trouvés dans le répertoire (CSV inclus) : {files_found}\n"
        f"  Fichiers à renommer selon le CSV : {csv_count}\n"
        f"  Fichiers marqués supprimés dans le CSV (non renommés) : {len(deleted)}\n"
        f"  Fichiers prêts à être renommés : {len(planned)}\n"
        f"  Erreurs bloquantes : {blocking} ; erreurs non bloquantes : {non_blocking}",
        file=sys.stderr,
    )
    if blocking:
        print("Vérification préalable en échec : aucun renommage lancé.", file=sys.stderr)
        print_error_table(errors)
        return 1

    confirmed = True
    confirmation_error = False
    if planned and not dry_run:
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
    log_renames = LOG.isEnabledFor(logging.INFO)
    for source, destination, identity in planned if confirmed else ():
        if dry_run:
            if log_renames:
                LOG.info("DRY-RUN : le fichier %r doit être renommé en %r", source, destination)
            processed += 1
            continue
        try:
            source_path = os.path.join(directory_path, source)
            current = os.lstat(source_path)
            if not stat.S_ISREG(current.st_mode) or file_identity(current) != identity:
                report_error(errors, "Source modifiée depuis la vérification", source)
                rename_errors += 1
                continue
            rename_without_overwrite(source_path, os.path.join(directory_path, destination))
        except OSError as error:
            errors.setdefault("Renommage impossible", []).append(source)
            LOG.error("Renommage impossible : %r -> %r : %s", source, destination, error)
            rename_errors += 1
            continue
        if log_renames:
            LOG.info("Renommé : %r -> %r", source, destination)
        processed += 1

    action = "fichier(s) à renommer (DRY-RUN)" if dry_run else "fichier(s) renommé(s)"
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
        "--name-column", default="imgName", metavar="COLONNE",
        help="colonne du nom de fichier actuel (défaut : %(default)s)",
    )
    parser.add_argument(
        "--date-column", default="originalCreationDate", metavar="COLONNE",
        help="colonne de la date de création (défaut : %(default)s)",
    )
    parser.add_argument(
        "--deleted-column", default="deleted", metavar="COLONNE",
        help="colonne indiquant un fichier supprimé, yes ou no ; les fichiers à yes ne sont pas renommés "
        "(défaut : %(default)s)",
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
    logging.addLevelName(logging.WARNING, "WARN")
    logging.basicConfig(level=args.log_level, format="%(levelname)s: %(message)s")
    return run(
        Path(args.directory), args.csv, args.name_column, args.date_column,
        dry_run=not args.yolo, deleted_column=args.deleted_column,
    )


if __name__ == "__main__":
    raise SystemExit(main())
