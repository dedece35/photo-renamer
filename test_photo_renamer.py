import csv
import ctypes
import errno
import logging
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import photo_renamer

EXAMPLES = (
    ("IMG_4382.MOV", "Tuesday June 13,2023 6:36 PM GMT", "2023-06-13"),
    ("IMG_9444.JPG", "Friday June 28,2024 12:07 PM GMT", "2024-06-28"),
    ("IMG_7698.HEIC", "Saturday September 16,2023 6:35 AM GMT", "2023-09-16"),
    ("IMG_5429.HEIC", "Sunday July 9,2023 10:21 PM GMT", "2023-07-09"),
)


class RenameTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.csv_name = "export.csv"

    def write_csv(self, rows, columns=("imgName", "originalCreationDate")):
        with (self.directory / self.csv_name).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow((*columns, "deleted", "favorite"))
            writer.writerow(())
            writer.writerows((name, raw_date, "no", "no") for name, raw_date in rows)

    def run_cli(self, *options, confirmation="o\n"):
        # Les tests demandent la simulation avec "--dry-run" ; sinon, le mode réel exige "--yolo".
        options = [option for option in options if option != "--dry-run"] if "--dry-run" in options else [*options, "--yolo"]
        return subprocess.run(
            [sys.executable, str(Path(photo_renamer.__file__).resolve()),
             "--directory", str(self.directory), "--csv", self.csv_name, *options],
            input=confirmation, capture_output=True, text=True, check=False,
        )

    def run_direct(self, *, dry_run=False):
        with patch("builtins.input", return_value="o"):
            return photo_renamer.run(
                self.directory, self.csv_name, "imgName", "originalCreationDate", dry_run=dry_run,
            )

    def test_help_describes_options_without_requiring_a_csv_or_directory(self):
        script = str(Path(photo_renamer.__file__).resolve())
        for flag in ("--help", "-h"):
            with self.subTest(flag=flag):
                result = subprocess.run(
                    [sys.executable, script, flag], input="", capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                for text in (
                    "Renomme en lot", "--directory", "--csv", "--name-column", "--date-column",
                    "--yolo", "simulation", "--log-level", "imgName", "originalCreationDate", "Photo Details.csv",
                ):
                    self.assertIn(text, result.stdout)

    def test_defaults_are_photo_details_csv_and_simulation_unless_yolo(self):
        self.csv_name = "Photo Details.csv"
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        source = self.directory / name
        source.touch()
        command = [sys.executable, str(Path(photo_renamer.__file__).resolve()), "--directory", str(self.directory)]

        simulation = subprocess.run(command, input="o\n", capture_output=True, text=True, check=False)
        self.assertEqual(simulation.returncode, 0, simulation.stderr)
        self.assertIn(f"DRY-RUN : le fichier {name!r} doit être renommé en '{prefix}_{name}'", simulation.stderr)
        self.assertNotIn("Lancer le renommage", simulation.stderr)
        self.assertTrue(source.is_file())

        result = subprocess.run([*command, "--yolo"], input="o\n", capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(source.exists())
        self.assertTrue((self.directory / f"{prefix}_{name}").is_file())

    def test_simulation_and_real_rename_use_the_original_files(self):
        self.write_csv((name, raw_date) for name, raw_date, _ in EXAMPLES)
        originals = {}
        for name, _, _ in EXAMPLES:
            source = self.directory / name
            source.write_text(name)
            originals[name] = source.stat()

        simulation = self.run_cli("--dry-run", "--log-level", "DEBUG")
        self.assertEqual(simulation.returncode, 0, simulation.stderr)
        self.assertIn("DEBUG:", simulation.stderr)
        self.assertIn("Colonnes CSV vérifiées : 'imgName', 'originalCreationDate' et 'deleted'", simulation.stderr)
        self.assertNotIn("Lancer le renommage", simulation.stderr)
        for name, _, prefix in EXAMPLES:
            self.assertIn(
                f"INFO: DRY-RUN : le fichier {name!r} doit être renommé en {f'{prefix}_{name}'!r}",
                simulation.stderr,
            )
            self.assertTrue((self.directory / name).exists())
            self.assertFalse((self.directory / f"{prefix}_{name}").exists())
        self.assertIn("Bilan final : 4 fichier(s) à renommer (DRY-RUN)", simulation.stderr)

        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Bilan final : 4 fichier(s) renommé(s) ; 0 fichier(s) en erreur de renommage.", result.stderr)
        self.assertEqual(
            {path.name for path in self.directory.iterdir()},
            {self.csv_name, *(f"{prefix}_{name}" for name, _, prefix in EXAMPLES)},
        )
        for name, _, prefix in EXAMPLES:
            destination = self.directory / f"{prefix}_{name}"
            self.assertEqual(destination.read_text(), name)
            self.assertTrue(os.path.samestat(originals[name], destination.stat()))

    def test_missing_matches_block_the_batch_before_any_rename(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv([(name, raw_date)], ("Nom", "Creation"))
        (self.directory / name).touch()
        (self.directory / "sans-csv.JPG").touch()

        for options in (("--dry-run",), ()):
            with self.subTest(options=options):
                result = self.run_cli("--name-column", "Nom", "--date-column", "Creation", *options)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("ERROR: Fichier absent du CSV : 'sans-csv.JPG'", result.stderr)
                self.assertIn("Erreurs bloquantes : 1", result.stderr)
                self.assertIn("Vérification préalable en échec : aucun renommage lancé.", result.stderr)
                for absent in ("DRY-RUN :", "Lancer le renommage", "Bilan final"):
                    self.assertNotIn(absent, result.stderr)
                self.assertTrue((self.directory / name).exists())
                self.assertFalse((self.directory / f"{prefix}_{name}").exists())

    def test_preflight_requires_directory_write_and_search_permissions_in_both_modes(self):
        name, raw_date, _ = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        (self.directory / name).touch()

        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                with (
                    patch.object(os, "access", return_value=False) as access,
                    self.assertLogs(photo_renamer.LOG, logging.INFO) as logs,
                ):
                    result = self.run_direct(dry_run=dry_run)

                access.assert_called_once_with(str(self.directory), os.W_OK | os.X_OK)
                self.assertEqual(result, 1)
                self.assertIn("Droits d'écriture ou de traversée insuffisants", logs.output[-1])
                self.assertNotIn("Inventaire du répertoire", "\n".join(logs.output))
                self.assertEqual({path.name for path in self.directory.iterdir()}, {name, self.csv_name})

    def test_unwritable_file_blocks_the_batch_in_both_modes(self):
        denied, valid = EXAMPLES[:2]
        self.write_csv([(denied[0], denied[1]), (valid[0], valid[1])])
        blocked_source = self.directory / denied[0]
        valid_source = self.directory / valid[0]
        blocked_source.write_text("inchangé")
        valid_source.touch()
        real_access = os.access

        def restrict_source(path, mode):
            if path == str(blocked_source) and mode & os.W_OK:
                return False
            return real_access(path, mode)

        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                with (
                    patch.object(os, "access", side_effect=restrict_source),
                    patch("builtins.input") as confirmation,
                    self.assertLogs(photo_renamer.LOG, logging.INFO) as logs,
                ):
                    result = photo_renamer.run(
                        self.directory, self.csv_name, "imgName", "originalCreationDate", dry_run=dry_run,
                    )
                self.assertEqual(result, 1)
                confirmation.assert_not_called()
                messages = "\n".join(record.getMessage() for record in logs.records)
                self.assertIn(f"Accès en écriture refusé au fichier : {denied[0]!r}", messages)
                self.assertNotIn("DRY-RUN :", messages)
                self.assertEqual(blocked_source.read_text(), "inchangé")
                self.assertTrue(valid_source.exists())
                self.assertFalse((self.directory / f"{valid[2]}_{valid[0]}").exists())

    def test_missing_csv_stops_before_directory_inventory(self):
        name, _, _ = EXAMPLES[0]
        (self.directory / name).touch()

        result = self.run_cli()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"ERROR: Fichier CSV introuvable : {self.directory / self.csv_name}", result.stderr)
        self.assertNotIn("Inventaire du répertoire", result.stderr)
        self.assertEqual({path.name for path in self.directory.iterdir()}, {name})

    def test_invalid_csv_location_or_column_options_are_rejected(self):
        cases = (
            (("--csv", "../export.csv"), "--csv attend un nom de fichier"),
            (("--date-column", "imgName"), "doivent être distinctes"),
            ((), "le CSV doit être un fichier ordinaire"),
        )
        (self.directory / self.csv_name).mkdir()
        empty_directory = self.run_cli("--directory", "")
        self.assertEqual(empty_directory.returncode, 2)
        self.assertIn("--directory ne peut pas être vide", empty_directory.stderr)
        for options, diagnostic in cases:
            with self.subTest(options=options):
                result = self.run_cli(*options)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(diagnostic, result.stderr)
                self.assertNotIn("Inventaire du répertoire", result.stderr)

    def test_csv_read_permission_error_stops_before_directory_inventory(self):
        name, raw_date, _ = EXAMPLES[0]
        (self.directory / name).touch()
        self.write_csv([(name, raw_date)])
        csv_path = self.directory / self.csv_name
        denied = PermissionError(errno.EACCES, "Permission denied", str(csv_path))

        with patch.object(Path, "open", side_effect=denied), self.assertLogs(photo_renamer.LOG) as logs:
            result = self.run_direct()

        self.assertEqual(result, 1)
        self.assertIn(
            (logging.ERROR, f"Accès en lecture refusé au fichier CSV : {csv_path}"),
            [(record.levelno, record.getMessage()) for record in logs.records],
        )
        self.assertNotIn("Inventaire du répertoire", "\n".join(logs.output))
        self.assertEqual({path.name for path in self.directory.iterdir()}, {name, self.csv_name})

    def test_missing_required_columns_stop_before_directory_inventory(self):
        name, raw_date, _ = EXAMPLES[0]
        source = self.directory / name
        source.write_text("source")
        for columns, missing in (
            (("Nom", "originalCreationDate"), ("imgName",)),
            (("imgName", "Creation"), ("originalCreationDate",)),
            (("Nom", "Creation"), ("imgName", "originalCreationDate")),
        ):
            with self.subTest(columns=columns):
                self.write_csv([(name, raw_date)], columns)
                result = self.run_cli()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(
                    "ERROR: Impossible de lire le CSV", result.stderr,
                )
                self.assertIn(
                    "colonnes obligatoires absentes de l'en-tête : "
                    + ", ".join(map(repr, missing)),
                    result.stderr,
                )
                self.assertNotIn("Inventaire du répertoire", result.stderr)
                self.assertEqual({path.name for path in self.directory.iterdir()}, {name, self.csv_name})
                self.assertEqual(source.read_text(), "source")

    def test_invalid_csv_stops_before_any_rename(self):
        name, raw_date, prefix = EXAMPLES[0]
        (self.directory / name).touch()
        for second, diagnostic in (
            (("invalid.JPG", "Friday June 31,2024 12:07 PM GMT"), "date invalide"),
            (("invalid.JPG", "28/06/2024"), "format de date invalide"),
            (("../externe.JPG", raw_date), "nom de fichier invalide"),
            ((name, raw_date), "nom en double"),
        ):
            with self.subTest(second=second):
                self.write_csv([(name, raw_date), second])
                result = self.run_cli()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(diagnostic, result.stderr)
                self.assertTrue((self.directory / name).exists())
                self.assertFalse((self.directory / f"{prefix}_{name}").exists())

    def test_deleted_files_are_not_renamed_and_are_listed_in_final_report(self):
        kept, removed_absent, removed_present = EXAMPLES[:3]
        with (self.directory / self.csv_name).open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("imgName", "originalCreationDate", "deleted"))
            writer.writerow((kept[0], kept[1], "no"))
            writer.writerow((removed_absent[0], "date ignorée", "yes"))
            writer.writerow((removed_present[0], removed_present[1], " YES "))
        for name in (kept[0], removed_present[0]):
            (self.directory / name).touch()

        for options in (("--dry-run", "--log-level", "DEBUG"), ()):
            with self.subTest(options=options):
                result = self.run_cli(*options)
                self.assertEqual(result.returncode, 0, result.stderr)
                if options:
                    self.assertIn(
                        f"Fichier marqué supprimé dans le CSV, non renommé : {removed_present[0]!r}", result.stderr,
                    )
                self.assertIn("Fichiers à renommer selon le CSV : 1", result.stderr)
                self.assertIn("Fichiers marqués supprimés dans le CSV (non renommés) : 2", result.stderr)
                report = result.stderr[result.stderr.index("Bilan final"):]
                self.assertIn(
                    f"Fichiers supprimés DONC non renommés : 2\n  {removed_present[0]!r}\n  {removed_absent[0]!r}",
                    report,
                )
                self.assertNotIn("Type d'erreur", report)
        self.assertTrue((self.directory / f"{kept[2]}_{kept[0]}").is_file())
        self.assertTrue((self.directory / removed_present[0]).is_file())
        self.assertFalse((self.directory / f"{removed_present[2]}_{removed_present[0]}").exists())

    def test_malformed_csv_headers_or_field_counts_are_rejected(self):
        csv_path = self.directory / self.csv_name
        header = "imgName,originalCreationDate,deleted\n"
        for contents, diagnostic in (
            ("imgName,originalCreationDate,deleted,imgName\n", "colonne 'imgName' en double"),
            ("imgName,originalCreationDate\n", "colonnes obligatoires absentes de l'en-tête : 'deleted'"),
            (header + 'IMG_4382.MOV,"Tuesday June 13,2023 6:36 PM GMT",peut-être\n', "(yes ou no attendu)"),
            (header + "\nIMG_4382.MOV\n", "ligne 3 : nombre de champs incorrect"),
            (header + 'IMG_4382.MOV,"date non fermée\n', "Impossible de lire le CSV"),
            (header + 'IMG"4382.MOV,"Tuesday June 13,2023 6:36 PM GMT",no\n', "guillemets CSV mal placés"),
        ):
            with self.subTest(contents=contents):
                csv_path.write_text(contents, encoding="utf-8")
                result = self.run_cli()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(diagnostic, result.stderr)
                self.assertNotIn("Inventaire du répertoire", result.stderr)

    def test_csv_entries_without_regular_file_are_reported_without_blocking(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv((entry, raw_date) for entry in (name, "dossier.JPG", "lien.JPG"))
        (self.directory / name).touch()
        (self.directory / "dossier.JPG").mkdir()
        (self.directory / "lien.JPG").symlink_to(self.directory / name)

        (self.directory / "autre.JPG").touch()
        self.write_csv((entry, raw_date) for entry in (name, "autre.JPG", "dossier.JPG", "lien.JPG", "absent.JPG"))

        for options in (("--dry-run",), ()):
            with self.subTest(options=options):
                result = self.run_cli(*options)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("Erreurs bloquantes : 0 ; erreurs non bloquantes : 3", result.stderr)
                self.assertNotIn("aucun renommage lancé", result.stderr)
                summary = result.stderr[result.stderr.index("Bilan final"):]
                self.assertIn("Fichier du CSV sans fichier ordinaire correspondant |      3 | 'absent.JPG'", summary)
                for entry in ("dossier.JPG", "lien.JPG"):
                    self.assertIn(f"| {entry!r}", summary)
        self.assertIn("Lancer le renommage", result.stderr)
        self.assertTrue((self.directory / f"{prefix}_{name}").is_file())
        self.assertTrue((self.directory / f"{prefix}_autre.JPG").is_file())
        self.assertTrue((self.directory / "lien.JPG").is_symlink())
        self.assertTrue((self.directory / "dossier.JPG").is_dir())

    def test_csv_listed_in_itself_is_never_renamed(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv((entry, raw_date) for entry in (name, self.csv_name))
        (self.directory / name).touch()

        result = self.run_cli()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"ERROR: Renommage du CSV interdit : {self.csv_name!r}", result.stderr)
        self.assertTrue((self.directory / self.csv_name).is_file())
        self.assertTrue((self.directory / f"{prefix}_{name}").is_file())

    def test_csv_must_be_a_regular_file_of_the_directory(self):
        with TemporaryDirectory() as external:
            target = Path(external) / self.csv_name
            target.write_text("imgName,originalCreationDate\n")
            (self.directory / self.csv_name).symlink_to(target)
            result = self.run_cli("--dry-run")
        self.assertEqual(result.returncode, 1)
        self.assertIn("le CSV doit être un fichier ordinaire du répertoire", result.stderr)
        self.assertNotIn("Inventaire du répertoire", result.stderr)

    def test_confirmation_and_summary_with_large_unused_csv_field(self):
        name, raw_date, prefix = EXAMPLES[0]
        source = self.directory / name
        source.touch()
        with (self.directory / self.csv_name).open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("imgName", "originalCreationDate", "deleted", "notes"))
            writer.writerow((name, raw_date, "no", 'commentaire "cité"\n' + "x" * 140_000))
        cancelled = self.run_cli(confirmation="n\n")
        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        self.assertIn("Renommage annulé", cancelled.stderr)
        self.assertTrue(source.is_file())
        unconfirmed = self.run_cli(confirmation="")
        self.assertEqual(unconfirmed.returncode, 1)
        self.assertIn("Confirmation indisponible", unconfirmed.stderr)
        self.assertTrue(source.is_file())
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in (
            "Fichiers ordinaires trouvés dans le répertoire (CSV inclus) : 2",
            "Fichiers à renommer selon le CSV : 1",
            "Fichiers prêts à être renommés : 1",
        ):
            self.assertLess(result.stderr.index(text), result.stderr.index("Lancer le renommage"))
        self.assertIn("Bilan final : 1 fichier(s) renommé(s) ; 0 fichier(s) en erreur de renommage.", result.stderr)
        self.assertTrue((self.directory / f"{prefix}_{name}").is_file())

    def test_source_replaced_during_confirmation_is_not_renamed(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        source = self.directory / name
        source.touch()

        def replace_source():
            source.unlink()
            source.write_text("autre fichier")
            return "oui"

        with patch("builtins.input", side_effect=replace_source), self.assertLogs(photo_renamer.LOG) as logs:
            result = photo_renamer.run(
                self.directory, self.csv_name, "imgName", "originalCreationDate", dry_run=False,
            )
        self.assertEqual(result, 1)
        self.assertIn("Source modifiée depuis la vérification", "\n".join(logs.output))
        self.assertEqual(source.read_text(), "autre fichier")
        self.assertFalse((self.directory / f"{prefix}_{name}").exists())

    def test_warn_level_hides_per_file_lines_but_keeps_summaries(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        (self.directory / name).touch()
        for options, summary in (
            (("--dry-run",), "Bilan final : 1 fichier(s) à renommer (DRY-RUN)"),
            ((), "Bilan final : 1 fichier(s) renommé(s) ; 0 fichier(s) en erreur de renommage."),
        ):
            with self.subTest(options=options):
                result = self.run_cli("--log-level", "WARN", *options)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("INFO:", result.stderr)
                self.assertIn("Fichiers prêts à être renommés : 1", result.stderr)
                self.assertIn(summary, result.stderr)
        self.assertTrue((self.directory / f"{prefix}_{name}").is_file())

    def test_existing_destination_is_not_overwritten(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        source = self.directory / name
        destination = self.directory / f"{prefix}_{name}"
        source.write_text("source")
        destination.write_text("destination")
        for options in (("--dry-run",), ()):
            with self.subTest(options=options):
                result = self.run_cli(*options)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("Destination déjà présente", result.stderr)
                self.assertEqual(source.read_text(), "source")
                self.assertEqual(destination.read_text(), "destination")

    def test_destination_created_after_inventory_is_not_overwritten(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        source = self.directory / name
        destination = self.directory / f"{prefix}_{name}"
        source.write_text("source")
        rename = photo_renamer.rename_without_overwrite

        def create_destination_then_rename(source_path, destination_path):
            destination.write_text("destination")
            rename(source_path, destination_path)

        with (
            patch.object(photo_renamer, "rename_without_overwrite", create_destination_then_rename),
            self.assertLogs(photo_renamer.LOG, logging.ERROR) as logs,
        ):
            result = self.run_direct()
        self.assertEqual(result, 1)
        self.assertIn("Renommage impossible", logs.output[0])
        self.assertEqual(source.read_text(), "source")
        self.assertEqual(destination.read_text(), "destination")

    def test_inventory_failure_leaves_prepared_files_untouched(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        (self.directory / name).touch()

        def interrupted_scan(entries):
            yield from entries
            raise OSError(errno.EIO, "Inventory interrupted")

        with os.scandir(self.directory) as entries:
            with patch.object(os, "scandir") as scan, self.assertLogs(photo_renamer.LOG, logging.ERROR) as logs:
                scan.return_value.__enter__.return_value = interrupted_scan(entries)
                result = self.run_direct()

        self.assertEqual(result, 1)
        self.assertIn("Inventaire impossible", logs.output[0])
        self.assertTrue((self.directory / name).is_file())
        self.assertFalse((self.directory / f"{prefix}_{name}").exists())

    def test_entry_and_destination_access_errors_block_the_batch(self):
        denied_entry, denied_destination, valid, changed = EXAMPLES
        self.write_csv((name, raw_date) for name, raw_date, _ in EXAMPLES)
        for name, _, _ in EXAMPLES:
            (self.directory / name).touch()
        entry = Mock()
        entry.name = denied_entry[0]
        entry.is_file.side_effect = PermissionError(errno.EACCES, "Permission denied")
        blocked_target = self.directory / f"{denied_destination[2]}_{denied_destination[0]}"
        changed_source = self.directory / changed[0]
        real_lstat = os.lstat

        def restricted_lstat(path):
            if path == os.fspath(blocked_target):
                raise PermissionError(errno.EACCES, "Permission denied", path)
            if path == os.fspath(changed_source):
                return real_lstat(self.directory)
            return real_lstat(path)

        with os.scandir(self.directory) as entries:
            visible_entries = [entry if item.name == entry.name else item for item in entries]
            with patch.object(os, "scandir") as scan, patch.object(os, "lstat", side_effect=restricted_lstat):
                scan.return_value.__enter__.return_value = iter(visible_entries)
                with self.assertLogs(photo_renamer.LOG, logging.ERROR) as logs:
                    result = self.run_direct()

        self.assertEqual(result, 1)
        errors = "\n".join(logs.output)
        self.assertIn(f"Impossible d'examiner {denied_entry[0]!r}", errors)
        self.assertIn(f"Impossible d'examiner {changed[0]!r} : [Errno {errno.ESTALE}]", errors)
        self.assertIn(f"Impossible de vérifier la destination {blocked_target.name!r}", errors)
        self.assertNotIn("sans fichier ordinaire correspondant", errors)
        for name, _, prefix in EXAMPLES:
            self.assertTrue((self.directory / name).is_file())
            self.assertFalse((self.directory / f"{prefix}_{name}").exists())

    def test_native_rename_failure_is_reported_without_creating_links_or_copies(self):
        name, raw_date, prefix = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        source = self.directory / name
        source.write_text("source")

        def denied(*_):
            ctypes.set_errno(errno.EACCES)
            return -1

        with (
            patch.object(photo_renamer, "_EXCLUSIVE_RENAME", denied),
            patch.object(os, "link") as link,
            redirect_stderr(StringIO()) as stderr,
            self.assertLogs(photo_renamer.LOG, logging.ERROR) as logs,
        ):
            result = self.run_direct()
        self.assertEqual(result, 1)
        link.assert_not_called()
        self.assertIn("Permission denied", logs.output[0])
        self.assertIn("Bilan final : 0 fichier(s) renommé(s) ; 1 fichier(s) en erreur de renommage.", stderr.getvalue())
        self.assertEqual({path.name for path in self.directory.iterdir()}, {name, self.csv_name})
        self.assertEqual(source.read_text(), "source")

    def test_exclusive_rename_uses_native_macos_and_linux_calls(self):
        calls = []

        class Native:
            def __init__(self, name):
                self.name = name

            def __call__(self, *args):
                calls.append((self.name, args))
                return 0

        libc = type("Libc", (), {"renamex_np": Native("renamex_np"), "renameat2": Native("renameat2")})()
        for platform, expected in (
            ("darwin", ("renamex_np", (b"a", b"b", photo_renamer.RENAME_EXCL))),
            ("linux", ("renameat2", (
                photo_renamer.AT_FDCWD, b"a", photo_renamer.AT_FDCWD, b"b", photo_renamer.RENAME_NOREPLACE,
            ))),
        ):
            with self.subTest(platform=platform), patch.object(sys, "platform", platform):
                rename = photo_renamer._load_exclusive_rename(libc)
                self.assertEqual(rename(b"a", b"b"), 0)
                self.assertEqual(calls.pop(), expected)
        for platform in ("darwin", "linux", "win32"):
            with self.subTest(missing=platform), patch.object(sys, "platform", platform):
                self.assertIsNone(photo_renamer._load_exclusive_rename(None))
        with patch.object(ctypes, "CDLL", side_effect=OSError):
            self.assertIsNone(photo_renamer._load_libc())

    def test_unsupported_system_is_rejected_before_any_check(self):
        name, raw_date, _ = EXAMPLES[0]
        self.write_csv([(name, raw_date)])
        (self.directory / name).touch()
        with (
            patch.object(photo_renamer, "_EXCLUSIVE_RENAME", None),
            self.assertLogs(photo_renamer.LOG, logging.INFO) as logs,
        ):
            result = self.run_direct(dry_run=True)
            with self.assertRaises(OSError) as error:
                photo_renamer.rename_without_overwrite("a", "b")
        self.assertEqual(result, 1)
        self.assertEqual(error.exception.errno, errno.ENOTSUP)
        self.assertIn("macOS ou Linux requis", logs.output[-1])
        self.assertNotIn("Lecture du CSV", "\n".join(logs.output))

    def test_error_table_lists_each_file_on_its_own_line(self):
        with redirect_stderr(StringIO()) as stderr:
            photo_renamer.print_error_table({"Fichier absent du CSV": ["b.JPG", "a.JPG"], "Autre": ["c.JPG"]})
        self.assertEqual(stderr.getvalue().splitlines(), [
            "Type d'erreur         | Nombre | Fichiers",
            "----------------------+--------+---------",
            "Fichier absent du CSV |      2 | 'a.JPG'",
            "                      |        | 'b.JPG'",
            "Autre                 |      1 | 'c.JPG'",
        ])


if __name__ == "__main__":
    unittest.main()
