import tempfile
import unittest
import zipfile
from pathlib import Path

from unturned_translator.core.comparison import compare_files, compare_folders
from unturned_translator.core.dat import read_dat
from unturned_translator.core.excel import (
    apply_xlsx_import,
    export_entries_to_xlsx,
    plan_xlsx_import,
    read_xlsx,
    write_xlsx,
)
from unturned_translator.core.export import preview_save, save_schinese
from unturned_translator.core.migration import (
    RecommendedAction,
    copy_old_translation,
    direct_copy_candidates,
    inspect_differences,
)
from unturned_translator.core.workshop import (
    SchineseExportItem,
    TranslationStatus,
    collect_schinese_export_items,
    delete_schinese_files,
    export_schinese_pack,
    find_schinese_files,
    scan_workshop_entries,
)


class CoreFeatureTests(unittest.TestCase):
    def test_partial_save_plan_a_allows_br_preserves_extra_keys_and_backups(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            english = root / "English.dat"
            target = root / "Schinese.dat"
            english.write_text(
                "Name Ranger {0}\nDescription <color=rare>Good</color> rifle.\nExtra Empty\n",
                encoding="utf-8",
            )
            target.write_text("Name 旧名\nAction_0_Text 喝掉\n", encoding="utf-8")

            # Plan A: only Name + Description translated, Extra left blank; <br> added in Chinese
            translations = {
                "name": "游骑兵 {0}",
                "description": "<color=rare>优质</color>步枪。<br>精准度高。",
                "extra": "",
            }
            preview = preview_save(english, translations, allow_partial=True)
            self.assertEqual((preview.translated_keys, preview.untranslated_keys), (2, 1))
            self.assertEqual(preview.extra_chinese_keys, ("Action_0_Text",))

            save_schinese(english, translations, allow_partial=True, keep_extra_keys=True)
            saved_doc = read_dat(target)
            self.assertEqual(
                [e.key for e in saved_doc.entries],
                ["Name", "Description", "Action_0_Text"],
            )
            self.assertIn("<br>", saved_doc.by_key()["description"].value)
            self.assertTrue((root / "Schinese.dat.bak").is_file())
            # English.dat stays untouched
            self.assertIn("Ranger {0}", english.read_text(encoding="utf-8"))

            # Missing placeholder still blocked
            with self.assertRaisesRegex(ValueError, "占位符"):
                preview_save(english, {"name": "游骑兵", "description": "", "extra": ""})

            # All blank cannot write empty Schinese.dat
            with self.assertRaisesRegex(ValueError, "至少需要填写一条"):
                preview_save(english, {"name": "", "description": "", "extra": ""})

    def test_workshop_status_distinguishes_placeholder_partial_and_translated(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cases = {
                "Missing": ("Name Apple\n", None),
                "Placeholder": ("Name Arrow\nDescription Pointing left.\n", "Name Arrow\nDescription Pointing left.\n"),
                "Partial": ("Name Gun\nDescription Long text.\n", "Name 步枪\n"),
                "TranslatedWithProperNoun": ("Name CB-98\nDescription Russian rifle.\n", "Name CB-98\nDescription 俄制狙击步枪。\n"),
                "Duplicate": ("Name A\nName B\n", None),
            }
            for name, (en_text, zh_text) in cases.items():
                d = root / name
                d.mkdir()
                (d / "English.dat").write_text(en_text, encoding="utf-8")
                if zh_text is not None:
                    (d / "Schinese.dat").write_text(zh_text, encoding="utf-8")

            entries = {e.relative_path.parent.name: e for e in scan_workshop_entries(root)}
            self.assertEqual(entries["Missing"].status, TranslationStatus.UNTRANSLATED)
            self.assertEqual(entries["Placeholder"].status, TranslationStatus.UNTRANSLATED_PLACEHOLDER)
            self.assertEqual(entries["Partial"].status, TranslationStatus.PARTIAL)
            self.assertEqual(entries["Partial"].progress_text, "1/2")
            self.assertEqual(entries["TranslatedWithProperNoun"].status, TranslationStatus.TRANSLATED)
            self.assertEqual(entries["Duplicate"].status, TranslationStatus.NEEDS_CHECK)

    def test_migration_skips_english_placeholder_and_backs_up_on_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old, new = root / "old", root / "new"
            for rel, old_en, old_zh, new_en, new_zh in (
                ("ValidCopy", "Name Apple\n", "Name 苹果\n", "Name Apple\n", None),
                ("PlaceholderCopy", "Name Decal #1\n", "Name Decal #1\n", "Name Decal #1\n", None),
                ("AlreadyNew", "Name Bread\n", "Name 旧面包\n", "Name Bread\n", "Name 新面包\n"),
                ("Modified", "Name Gun\nDescription Old\n", "Name 枪\nDescription 旧\n", "Name Gun\nDescription New\n", None),
            ):
                (old / rel).mkdir(parents=True)
                (new / rel).mkdir(parents=True)
                (old / rel / "English.dat").write_text(old_en, encoding="utf-8")
                (old / rel / "Schinese.dat").write_text(old_zh, encoding="utf-8")
                (new / rel / "English.dat").write_text(new_en, encoding="utf-8")
                if new_zh is not None:
                    (new / rel / "Schinese.dat").write_text(new_zh, encoding="utf-8")

            diffs = compare_folders(old, new)
            insp = {i.difference.relative_path.parent.name: i for i in inspect_differences(diffs)}
            self.assertEqual(insp["ValidCopy"].action, RecommendedAction.DIRECT_COPY)
            self.assertTrue(insp["ValidCopy"].can_direct_copy)
            self.assertEqual(insp["PlaceholderCopy"].action, RecommendedAction.OLD_UNTRANSLATED)
            self.assertFalse(insp["PlaceholderCopy"].can_direct_copy)
            self.assertEqual(insp["AlreadyNew"].action, RecommendedAction.KEEP_NEW_CHINESE)
            self.assertEqual(insp["Modified"].action, RecommendedAction.TRANSLATE_MODIFIED)

            candidates = direct_copy_candidates(diffs)
            self.assertEqual([c.relative_path.parent.name for c in candidates], ["ValidCopy"])

            copy_old_translation(insp["ValidCopy"].difference, overwrite=False)
            self.assertEqual((new / "ValidCopy" / "Schinese.dat").read_text(encoding="utf-8"), "Name 苹果\n")

            with self.assertRaisesRegex(ValueError, "未翻译的英文原文"):
                copy_old_translation(insp["PlaceholderCopy"].difference, overwrite=False)

            with self.assertRaises(FileExistsError):
                copy_old_translation(insp["AlreadyNew"].difference, overwrite=False)

            copy_old_translation(insp["AlreadyNew"].difference, overwrite=True)
            self.assertEqual((new / "AlreadyNew" / "Schinese.dat").read_text(encoding="utf-8"), "Name 旧面包\n")
            self.assertEqual((new / "AlreadyNew" / "Schinese.dat.bak").read_text(encoding="utf-8"), "Name 新面包\n")

    def test_excel_export_and_roundtrip_import_including_shared_strings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / "workshop"
            (ws / "Items" / "Gun").mkdir(parents=True)
            (ws / "Items" / "Food").mkdir(parents=True)
            (ws / "Items" / "Gun" / "English.dat").write_text("Name Rifle {0}\nDescription Good gun.\n", encoding="utf-8")
            (ws / "Items" / "Food" / "English.dat").write_text("Name Apple\n", encoding="utf-8")
            (ws / "Items" / "Food" / "Schinese.dat").write_text("Name 苹果\n", encoding="utf-8")

            entries = scan_workshop_entries(ws)
            out_xlsx = root / "out.xlsx"
            summary = export_entries_to_xlsx(
                entries,
                out_xlsx,
                columns=["relative_path", "key", "english", "chinese", "entry_status"],
                row_filter="untranslated",
            )
            self.assertEqual((summary.file_count, summary.row_count), (1, 2))

            headers, rows = read_xlsx(out_xlsx)
            self.assertEqual(headers, ["相对路径", "键名", "英文原文", "中文译文", "条目状态"])
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0][1], "Name")

            # Simulate user editing Excel and saving with sharedStrings + sparse cells + <br> + bad row + traversal
            edited_xlsx = root / "edited.xlsx"
            write_xlsx(
                edited_xlsx,
                ["相对路径", "键名", "英文原文", "中文译文"],
                [
                    ["Items/Gun/English.dat", "Name", "Rifle {0}", "步枪 {0}"],
                    ["Items/Gun/English.dat", "Description", "Good gun.", "好枪。<br>后坐力小。"],
                    ["Items/Food/English.dat", "Name", "Apple", "红苹果"],
                    ["../escape/English.dat", "Name", "Bad", "越界"],
                ],
            )

            # Without overwrite_existing_values, Food keeps "苹果"
            plan_no_ow = plan_xlsx_import(ws, edited_xlsx, overwrite_existing_values=False)
            self.assertEqual(len(plan_no_ow.file_plans), 1)
            self.assertEqual(len(plan_no_ow.errors), 1)

            # With overwrite_existing_values=True, both Gun and Food update
            plan_ow = plan_xlsx_import(ws, edited_xlsx, overwrite_existing_values=True)
            self.assertEqual(len(plan_ow.file_plans), 2)
            written, failed = apply_xlsx_import(plan_ow)
            self.assertEqual((written, failed), (2, []))
            self.assertEqual(
                read_dat(ws / "Items" / "Gun" / "Schinese.dat").by_key()["description"].value,
                "好枪。<br>后坐力小。",
            )
            self.assertEqual(
                read_dat(ws / "Items" / "Food" / "Schinese.dat").by_key()["name"].value,
                "红苹果",
            )
            self.assertTrue((ws / "Items" / "Food" / "Schinese.dat.bak").is_file())

            # Test reading an Excel-style sharedStrings.xml workbook directly
            sst_xlsx = root / "sst.xlsx"
            with zipfile.ZipFile(sst_xlsx, "w") as zf:
                zf.writestr(
                    "xl/sharedStrings.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">'
                    '<si><t>相对路径</t></si><si><t>键名</t></si><si><t>中文译文</t></si>'
                    '<si><r><t>测试</t></r><r><t>富文本</t></r></si></sst>',
                )
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                    '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="D1" t="s"><v>2</v></c></row>'
                    '<row r="2"><c r="A2" t="inlineStr"><is><t>Items/Food/English.dat</t></is></c>'
                    '<c r="B2" t="inlineStr"><is><t>Name</t></is></c>'
                    '<c r="D2" t="s"><v>3</v></c></row>'
                    '</sheetData></worksheet>',
                )
            h2, r2 = read_xlsx(sst_xlsx)
            self.assertEqual(h2, ["相对路径", "键名", "", "中文译文"])
            self.assertEqual(r2, [["Items/Food/English.dat", "Name", "", "测试富文本"]])

    def test_delete_schinese_files_is_strictly_confined(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "pack"
            outside = root / "other"
            (target / "A").mkdir(parents=True)
            (target / "Orphan").mkdir(parents=True)
            outside.mkdir()
            (target / "A" / "English.dat").write_text("Name A\n", encoding="utf-8")
            (target / "A" / "Schinese.dat").write_text("Name 甲\n", encoding="utf-8")
            (target / "Orphan" / "Schinese.dat").write_text("Name 孤儿\n", encoding="utf-8")
            (outside / "Schinese.dat").write_text("Name 外部\n", encoding="utf-8")

            found = find_schinese_files(target)
            self.assertEqual(len(found), 2)

            deleted, errors = delete_schinese_files(
                [*found, target / "A" / "English.dat", outside / "Schinese.dat"],
                allowed_root=target,
            )
            self.assertEqual(deleted, 2)
            self.assertEqual(len(errors), 2)
            self.assertTrue((target / "A" / "English.dat").is_file())
            self.assertTrue((outside / "Schinese.dat").is_file())
            self.assertFalse((target / "A" / "Schinese.dat").exists())
            self.assertFalse((target / "Orphan" / "Schinese.dat").exists())

    def test_export_schinese_pack_folder_zip_filters_and_safety(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "MyMod"
            (src / "Bundles" / "Items" / "Rifle").mkdir(parents=True)
            (src / "Bundles" / "Items" / "Decal").mkdir(parents=True)
            (src / "Localization" / "Extra").mkdir(parents=True)

            # Translated item + heavy non-localization assets + backup file (must NOT be exported)
            (src / "Bundles" / "Items" / "Rifle" / "English.dat").write_text("Name Rifle\n", encoding="utf-8")
            (src / "Bundles" / "Items" / "Rifle" / "Schinese.dat").write_text("Name 步枪\n", encoding="utf-8")
            (src / "Bundles" / "Items" / "Rifle" / "Schinese.dat.bak").write_text("Name 旧步枪\n", encoding="utf-8")
            (src / "Bundles" / "Items" / "Rifle" / "Rifle.unity3d").write_bytes(b"\x00" * 1024)

            # English-only placeholder Schinese.dat
            (src / "Bundles" / "Items" / "Decal" / "English.dat").write_text("Name Decal\n", encoding="utf-8")
            (src / "Bundles" / "Items" / "Decal" / "Schinese.dat").write_text("Name Decal\n", encoding="utf-8")

            # Orphan Schinese.dat (no English.dat)
            (src / "Localization" / "Extra" / "Schinese.dat").write_text("Hint 提示\n", encoding="utf-8")

            entries = scan_workshop_entries(src)
            status_map = {e.source: e.status for e in entries}

            # Default: skip placeholder, include orphan -> 2 files
            col = collect_schinese_export_items(
                src,
                scope="all",
                entry_status_by_source=status_map,
                skip_placeholders=True,
                include_orphans=True,
            )
            self.assertEqual(
                [i.relative_path.as_posix() for i in col.items],
                ["Bundles/Items/Rifle/Schinese.dat", "Localization/Extra/Schinese.dat"],
            )
            self.assertEqual(col.skipped_placeholders, 1)
            self.assertEqual(col.skipped_orphans, 0)

            # Subfolder scope excluding orphans -> only Rifle
            sub_col = collect_schinese_export_items(
                src,
                scope="subfolder",
                subfolder=Path("Bundles"),
                entry_status_by_source=status_map,
                skip_placeholders=False,
                include_orphans=False,
            )
            self.assertEqual(len(sub_col.items), 2)  # Rifle + Decal

            # Entries scope (only checked Rifle)
            rifle_entry = [e for e in entries if e.relative_path.parent.name == "Rifle"]
            entry_col = collect_schinese_export_items(src, scope="entries", entries=rifle_entry)
            self.assertEqual([i.relative_path.as_posix() for i in entry_col.items], ["Bundles/Items/Rifle/Schinese.dat"])

            # Export to folder with wrap_with_root_name=True
            out_dir = root / "release"
            res = export_schinese_pack(src, col.items, out_dir, mode="folder", wrap_with_root_name=True)
            self.assertEqual(res.output_path, out_dir / "MyMod")
            self.assertEqual((res.created_count, res.overwritten_count, res.skipped_existing_count), (2, 0, 0))
            exported_files = sorted(p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*") if p.is_file())
            self.assertEqual(
                exported_files,
                ["MyMod/Bundles/Items/Rifle/Schinese.dat", "MyMod/Localization/Extra/Schinese.dat"],
            )
            self.assertEqual(
                (out_dir / "MyMod" / "Bundles" / "Items" / "Rifle" / "Schinese.dat").read_text(encoding="utf-8"),
                "Name 步枪\n",
            )

            # Re-export with overwrite=False skips existing files
            res_skip = export_schinese_pack(
                src, col.items, out_dir, mode="folder", wrap_with_root_name=True, overwrite=False
            )
            self.assertEqual((res_skip.created_count, res_skip.overwritten_count, res_skip.skipped_existing_count), (0, 0, 2))

            # Re-export with overwrite=True overwrites cleanly
            res_ow = export_schinese_pack(
                src, col.items, out_dir, mode="folder", wrap_with_root_name=True, overwrite=True
            )
            self.assertEqual((res_ow.created_count, res_ow.overwritten_count, res_ow.skipped_existing_count), (0, 2, 0))

            # Export to zip without root wrapper
            out_zip = root / "pack.zip"
            zip_res = export_schinese_pack(src, col.items, out_zip, mode="zip", wrap_with_root_name=False)
            self.assertEqual(zip_res.exported_count, 2)
            with zipfile.ZipFile(out_zip, "r") as zf:
                self.assertEqual(
                    sorted(zf.namelist()),
                    ["Bundles/Items/Rifle/Schinese.dat", "Localization/Extra/Schinese.dat"],
                )
                self.assertEqual(
                    zf.read("Bundles/Items/Rifle/Schinese.dat"),
                    (src / "Bundles" / "Items" / "Rifle" / "Schinese.dat").read_bytes(),
                )

            # Safety guards: cannot export into source root or inside source root
            with self.assertRaisesRegex(ValueError, "源父文件夹"):
                export_schinese_pack(src, col.items, src, mode="folder", wrap_with_root_name=False)
            with self.assertRaisesRegex(ValueError, "源父文件夹"):
                export_schinese_pack(src, col.items, src / "SubExport", mode="folder", wrap_with_root_name=False)
            with self.assertRaisesRegex(ValueError, "源父文件夹"):
                export_schinese_pack(src, col.items, root, mode="folder", wrap_with_root_name=True)

            # Safety guard: cannot export non-Schinese.dat file
            bad_item = SchineseExportItem(
                source=src / "Bundles" / "Items" / "Rifle" / "English.dat",
                relative_path=Path("Bundles/Items/Rifle/English.dat"),
                size_bytes=11,
            )
            with self.assertRaisesRegex(ValueError, "仅允许导出 Schinese.dat"):
                export_schinese_pack(src, [bad_item], out_dir / "bad", mode="folder")


if __name__ == "__main__":
    unittest.main()
