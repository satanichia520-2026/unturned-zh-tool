import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from unturned_translator.core import OperationCancelled, parallel_map_ordered
from unturned_translator.core.assets import (
    scan_asset_catalog,
    structured_attributes,
    unturned_richtext_to_html,
)
from unturned_translator.core.comparison import (
    Change,
    KeyChange,
    RecommendedAction,
    compare_and_inspect_files,
    compare_and_inspect_folders,
    compare_files,
    compare_folders,
    compare_keys,
    copy_old_translation,
    direct_copy_candidates,
    inspect_differences,
)
from unturned_translator.core.dat import read_dat
from unturned_translator.core.excel import (
    apply_xlsx_import,
    export_entries_to_xlsx,
    plan_xlsx_import,
    read_xlsx,
    write_xlsx,
)
from unturned_translator.core.export import preview_save, save_schinese
from unturned_translator.core.json_io import (
    JSON_FORMAT_VERSION,
    apply_json_import,
    export_entries_to_json,
    plan_json_import,
)
from unturned_translator.core.map_locations import (
    LocationCategory,
    export_map_locations_to_json,
    export_map_locations_to_xlsx,
    load_map_locations,
    read_map_locations_from_json,
    read_map_locations_from_xlsx,
    save_map_locations,
)
from unturned_translator.core.steam import (
    default_icons_save_dir,
    detect_unturned_paths,
    parse_library_folders_vdf,
    validate_game_path,
    validate_icons_path,
    validate_workshop_path,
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

    def test_map_locations_parse_classify_save_excel_and_pack_opt_in(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            map_dir = root / "TestMap"
            (map_dir / "Environment").mkdir(parents=True)
            (map_dir / "Bundles" / "ItemA").mkdir(parents=True)

            # Level.dat: version=2, 8-byte SteamID, size=3 (Large 4096 -> +-2048), type=0
            (map_dir / "Level.dat").write_bytes(bytes([2, 1, 2, 3, 4, 5, 6, 7, 8, 3, 0]))

            # Level.hierarchy with 1 non-location block + 3 LocationDevkitNodes (main, hidden, out-of-bounds)
            hierarchy_content = (
                '"Available_Instance_ID" "10"\r\n'
                '"Items"\r\n'
                '[\r\n'
                '\t{\r\n'
                '\t\t"Type" "SDG.Framework.Devkit.EffectVolume, Assembly-CSharp"\r\n'
                '\t\t"Instance_ID" "1"\r\n'
                '\t\t"Item"\r\n'
                '\t\t{\r\n'
                '\t\t\t"Shape" "Box"\r\n'
                '\t\t}\r\n'
                '\t}\r\n'
                '\t{\r\n'
                '\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp, Version=0.0.0.0"\r\n'
                '\t\t"Instance_ID" "2"\r\n'
                '\t\t"Item"\r\n'
                '\t\t{\r\n'
                '\t\t\t"Position"\r\n'
                '\t\t\t{\r\n'
                '\t\t\t\t"X" "120.5"\r\n'
                '\t\t\t\t"Y" "30.0"\r\n'
                '\t\t\t\t"Z" "-500.0"\r\n'
                '\t\t\t}\r\n'
                '\t\t\t"LocationName" "Al Wafra"\r\n'
                '\t\t\t"IsVisibleOnMap" "true"\r\n'
                '\t\t}\r\n'
                '\t}\r\n'
                '\t{\r\n'
                '\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\r\n'
                '\t\t"Instance_ID" "3"\r\n'
                '\t\t"Item"\r\n'
                '\t\t{\r\n'
                '\t\t\t"Position"\r\n'
                '\t\t\t{\r\n'
                '\t\t\t\t"X" "10.0"\r\n'
                '\t\t\t\t"Y" "20.0"\r\n'
                '\t\t\t\t"Z" "15.0"\r\n'
                '\t\t\t}\r\n'
                '\t\t\t"LocationName" "Secret Spot"\r\n'
                '\t\t\t"IsVisibleOnMap" "false"\r\n'
                '\t\t}\r\n'
                '\t}\r\n'
                '\t{\r\n'
                '\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\r\n'
                '\t\t"Instance_ID" "4"\r\n'
                '\t\t"Item"\r\n'
                '\t\t{\r\n'
                '\t\t\t"Position"\r\n'
                '\t\t\t{\r\n'
                '\t\t\t\t"X" "-3800.0"\r\n'
                '\t\t\t\t"Y" "50.0"\r\n'
                '\t\t\t\t"Z" "-3200.0"\r\n'
                '\t\t\t}\r\n'
                '\t\t\t"LocationName" "Final_Area"\r\n'
                '\t\t\t"IsVisibleOnMap" "true"\r\n'
                '\t\t}\r\n'
                '\t}\r\n'
                ']\r\n'
            )
            (map_dir / "Level.hierarchy").write_bytes(hierarchy_content.encode("utf-8"))

            # Environment/Nodes.dat (ver 9, 3 nodes: 1 matching location, 1 legacy-only location, 1 airdrop)
            nodes_buf = bytearray([9, 3])
            nodes_buf.extend(struct.pack("<fff", 120.5, 30.0, -500.0))
            nodes_buf.append(0)
            nodes_buf.append(len(b"Al Wafra"))
            nodes_buf.extend(b"Al Wafra")
            nodes_buf.extend(struct.pack("<fff", -3900.0, 40.0, 1000.0))
            nodes_buf.append(0)
            nodes_buf.append(len(b"Legacy_Only"))
            nodes_buf.extend(b"Legacy_Only")
            nodes_buf.extend(struct.pack("<fff", 50.0, 10.0, 50.0))
            nodes_buf.append(5)  # AIRDROP
            nodes_buf.extend(struct.pack("<H", 1234))
            (map_dir / "Environment" / "Nodes.dat").write_bytes(bytes(nodes_buf))

            # Existing map-level English.dat and Schinese.dat (with Description/Tip_0) + item Schinese.dat
            (map_dir / "English.dat").write_text("Description Desert map.\nTip_0 Stay hydrated.\n", encoding="utf-8")
            (map_dir / "Schinese.dat").write_text(
                "Name 测试地图\nDescription 沙漠地图。\nTip_0 注意补水。\n", encoding="utf-8"
            )
            (map_dir / "Bundles" / "ItemA" / "English.dat").write_text("Name Hat\n", encoding="utf-8")
            (map_dir / "Bundles" / "ItemA" / "Schinese.dat").write_text("Name 帽子\n", encoding="utf-8")

            orig_hierarchy_bytes = (map_dir / "Level.hierarchy").read_bytes()
            orig_nodes_bytes = (map_dir / "Environment" / "Nodes.dat").read_bytes()

            doc = load_map_locations(map_dir)
            self.assertEqual(doc.map_size.name, "Large")
            self.assertEqual(doc.main_count, 1)
            self.assertEqual(doc.other_count, 3)
            self.assertTrue(doc.nodes_dat_parsed)
            self.assertTrue(doc.schinese_exists)
            by_name = {n.name: n for n in doc.nodes}
            self.assertEqual(by_name["Al Wafra"].category, LocationCategory.MAIN_MAP)
            self.assertEqual(by_name["Al Wafra"].dat_key, "Al_Wafra")
            self.assertEqual(by_name["Al Wafra"].translated_name, "")
            self.assertEqual(by_name["Secret Spot"].category, LocationCategory.OTHER)
            self.assertEqual(by_name["Final_Area"].category, LocationCategory.OTHER)
            self.assertEqual(by_name["Legacy_Only"].category, LocationCategory.OTHER)

            # Excel export + roundtrip read (keyed by Schinese.dat key)
            xlsx = root / "locs.xlsx"
            exported_n, _ = export_map_locations_to_xlsx(
                doc, xlsx, current_edits={by_name["Al Wafra"].node_id: "瓦夫拉"}, only_main_map=True
            )
            self.assertEqual(exported_n, 1)
            imported = read_map_locations_from_xlsx(xlsx)
            self.assertEqual(imported["Al_Wafra"], "瓦夫拉")

            # Save changes -> writes ONLY to <map_root>/Schinese.dat; Level.hierarchy & Nodes.dat untouched!
            save_res = save_map_locations(doc, {by_name["Al Wafra"].node_id: "瓦夫拉"})
            self.assertEqual(save_res.updated_count, 1)
            self.assertEqual(save_res.removed_count, 0)
            self.assertFalse(save_res.created)
            self.assertTrue((map_dir / "Schinese.dat.bak").is_file())
            self.assertFalse((map_dir / "Level.hierarchy.bak").exists())
            self.assertFalse((map_dir / "Environment" / "Nodes.dat.bak").exists())
            self.assertEqual((map_dir / "Level.hierarchy").read_bytes(), orig_hierarchy_bytes)
            self.assertEqual((map_dir / "Environment" / "Nodes.dat").read_bytes(), orig_nodes_bytes)

            # Existing Description/Tip_0/Name preserved alongside Al_Wafra
            zh_doc = read_dat(map_dir / "Schinese.dat")
            zh_map = zh_doc.by_key()
            self.assertEqual(zh_map["name"].value, "测试地图")
            self.assertEqual(zh_map["description"].value, "沙漠地图。")
            self.assertEqual(zh_map["tip_0"].value, "注意补水。")
            self.assertEqual(zh_map["al_wafra"].value, "瓦夫拉")

            reloaded = load_map_locations(map_dir)
            self.assertEqual(reloaded.nodes[0].name, "Al Wafra")
            self.assertEqual(reloaded.nodes[0].translated_name, "瓦夫拉")
            self.assertEqual(reloaded.main_translated_count, 1)

            # Saving English.dat via manual page (save_schinese) preserves map location keys automatically
            save_schinese(
                map_dir / "English.dat",
                {"description": "更新后的沙漠地图。", "tip_0": "记得带水。"},
            )
            zh_after_manual = read_dat(map_dir / "Schinese.dat").by_key()
            self.assertEqual(zh_after_manual["description"].value, "更新后的沙漠地图。")
            self.assertEqual(zh_after_manual["al_wafra"].value, "瓦夫拉")

            # Pure Schinese pack export automatically includes map root Schinese.dat without Level.hierarchy
            col = collect_schinese_export_items(map_dir, scope="all")
            out_dir = root / "out_pack"
            exp_res = export_schinese_pack(
                map_dir, col.items, out_dir, mode="folder", wrap_with_root_name=True
            )
            self.assertEqual(exp_res.exported_count, 2)
            self.assertTrue((out_dir / "TestMap" / "Schinese.dat").is_file())
            self.assertTrue((out_dir / "TestMap" / "Bundles" / "ItemA" / "Schinese.dat").is_file())
            self.assertFalse((out_dir / "TestMap" / "Level.hierarchy").exists())
            self.assertFalse((out_dir / "TestMap" / "Environment" / "Nodes.dat").exists())

            # Clearing translation removes Al_Wafra from Schinese.dat while preserving Description/Tip_0
            clear_res = save_map_locations(reloaded, {by_name["Al Wafra"].node_id: ""})
            self.assertEqual(clear_res.updated_count, 0)
            self.assertEqual(clear_res.removed_count, 1)
            zh_cleared = read_dat(map_dir / "Schinese.dat").by_key()
            self.assertNotIn("al_wafra", zh_cleared)
            self.assertEqual(zh_cleared["description"].value, "更新后的沙漠地图。")

    def test_steam_vdf_detection_and_path_validators_and_scan_cancel(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            steam = root / "Steam"
            lib2 = root / "GameDrive" / "SteamLibrary"
            (steam / "steamapps").mkdir(parents=True)
            (lib2 / "steamapps" / "common" / "Unturned" / "Maps" / "PEI").mkdir(parents=True)
            (lib2 / "steamapps" / "common" / "Unturned" / "Unturned.exe").write_bytes(b"MZ")
            (lib2 / "steamapps" / "workshop" / "content" / "304930" / "123456").mkdir(parents=True)
            (lib2 / "steamapps" / "workshop" / "content" / "304930" / "987654").mkdir(parents=True)

            vdf = steam / "steamapps" / "libraryfolders.vdf"
            escaped_steam = str(steam).replace("\\", "\\\\")
            escaped_lib2 = str(lib2).replace("\\", "\\\\")
            vdf.write_text(
                '"libraryfolders"\n{\n'
                f'\t"0"\n\t{{\n\t\t"path"\t\t"{escaped_steam}"\n\t}}\n'
                f'\t"1"\n\t{{\n\t\t"path"\t\t"{escaped_lib2}"\n\t}}\n'
                '}\n',
                encoding="utf-8",
            )

            libs = parse_library_folders_vdf(vdf)
            self.assertEqual(len(libs), 2)

            detected = detect_unturned_paths(extra_steam_roots=[steam])
            self.assertEqual(detected.game_path, lib2 / "steamapps" / "common" / "Unturned")
            self.assertEqual(detected.workshop_path, lib2 / "steamapps" / "workshop" / "content" / "304930")

            gv = validate_game_path(str(detected.game_path))
            self.assertTrue(gv.valid)
            self.assertEqual(gv.item_count, 1)

            wv = validate_workshop_path(str(detected.workshop_path))
            self.assertTrue(wv.valid)
            self.assertEqual(wv.item_count, 2)

            # Default Icons directory resolves to sibling app_dir/Icons
            app_dir = root / "AppDir"
            found_icons = default_icons_save_dir(app_dir=app_dir)
            self.assertEqual(found_icons, app_dir / "Icons")
            found_icons.mkdir(parents=True)
            (found_icons / "0123456789abcdef0123456789abcdef.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            iv = validate_icons_path(str(found_icons))
            self.assertTrue(iv.valid)
            self.assertEqual(iv.item_count, 1)

            # Verify scan cancellation raises OperationCancelled promptly
            with self.assertRaises(OperationCancelled):
                scan_workshop_entries(lib2, cancel_check=lambda: True)

    def test_asset_catalog_vanilla_merge_crafting_tree_cycles_and_references(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            vanilla = root / "Unturned" / "Bundles"
            mod = root / "ModPack" / "Bundles"

            # Vanilla base material: Metal Scrap #67 and Blowtorch #76
            (vanilla / "Items" / "Supplies" / "Metal_Scrap").mkdir(parents=True)
            (vanilla / "Items" / "Supplies" / "Metal_Scrap" / "Metal_Scrap.dat").write_text(
                "Type Supply\nRarity Common\nID 67\n", encoding="utf-8"
            )
            (vanilla / "Items" / "Supplies" / "Metal_Scrap" / "English.dat").write_text(
                "Name Metal Scrap\n", encoding="utf-8"
            )
            (vanilla / "Items" / "Supplies" / "Metal_Scrap" / "Schinese.dat").write_text(
                "Name 金属废料\n", encoding="utf-8"
            )

            # Mod intermediate alloy #5001 crafted from 3x Metal Scrap #67
            (mod / "Items" / "Supplies" / "Alloy").mkdir(parents=True)
            (mod / "Items" / "Supplies" / "Alloy" / "Alloy.dat").write_text(
                "GUID 11111111111111111111111111111111\nType Supply\nRarity Uncommon\nID 5001\n"
                "Blueprints 1\nBlueprint_0_Type Tool\nBlueprint_0_Supplies 1\n"
                "Blueprint_0_Supply_0_ID 67\nBlueprint_0_Supply_0_Amount 3\n",
                encoding="utf-8",
            )
            (mod / "Items" / "Supplies" / "Alloy" / "English.dat").write_text("Name Alloy Bar\n", encoding="utf-8")
            (mod / "Items" / "Supplies" / "Alloy" / "Schinese.dat").write_text("Name 合金锭\n", encoding="utf-8")

            # Mod gun #5002 crafted from 2x Alloy #5001
            (mod / "Items" / "Guns" / "Railgun").mkdir(parents=True)
            (mod / "Items" / "Guns" / "Railgun" / "Railgun.dat").write_text(
                "GUID 22222222222222222222222222222222\nType Gun\nRarity Epic\nID 5002\n"
                "Range 250\nPlayer_Damage 85\nSemi\nAuto\nMagazine 5001\n"
                "Blueprints 1\nBlueprint_0_Type Tool\nBlueprint_0_Supplies 1\n"
                "Blueprint_0_Supply_0_ID 5001\nBlueprint_0_Supply_0_Amount 2\n"
                "Blueprint_0_Skill Craft\nBlueprint_0_Level 3\n",
                encoding="utf-8",
            )
            (mod / "Items" / "Guns" / "Railgun" / "English.dat").write_text(
                "Name Railgun\nDescription <color=epic>High</color><br>velocity.\n", encoding="utf-8"
            )
            (mod / "Items" / "Guns" / "Railgun" / "Schinese.dat").write_text(
                "Name 磁轨步枪\nDescription <color=epic>高初速</color><br>武器。\n", encoding="utf-8"
            )

            # Mod Spawn table + Vendor referencing Railgun #5002
            (mod / "Spawns" / "Military_Table").mkdir(parents=True)
            (mod / "Spawns" / "Military_Table" / "Military_Table.dat").write_text(
                "Type Spawn\nID 9001\nTables 1\nTable_0_Asset_ID 5002\nTable_0_Weight 10\n", encoding="utf-8"
            )
            (mod / "NPCs" / "Shop").mkdir(parents=True)
            (mod / "NPCs" / "Shop" / "Shop.dat").write_text(
                "Type Vendor\nID 9002\nSelling 1\nSelling_0_ID 5002\nSelling_0_Cost 500\n", encoding="utf-8"
            )

            # Cycle test: A #6001 <-> B #6002
            for cid, other in ((6001, 6002), (6002, 6001)):
                d = mod / "Items" / "Supplies" / f"Cyc_{cid}"
                d.mkdir(parents=True)
                (d / f"Cyc_{cid}.dat").write_text(
                    f"Type Supply\nID {cid}\nBlueprints 1\nBlueprint_0_Type Tool\n"
                    f"Blueprint_0_Supplies 1\nBlueprint_0_Supply_0_ID {other}\n",
                    encoding="utf-8",
                )

            cat = scan_asset_catalog(mod, vanilla_root=root / "Unturned")
            railgun = cat.resolve_item(5002)
            scrap = cat.resolve_item(67)
            self.assertIsNotNone(railgun)
            self.assertIsNotNone(scrap)
            self.assertEqual(scrap.origin, "vanilla")
            self.assertEqual(scrap.display_name, "金属废料")

            # Crafting tree expands 2 levels: Railgun -> 2x Alloy -> 6x Metal Scrap
            tree = cat.build_crafting_tree(railgun.key)
            self.assertEqual(len(tree.children), 1)
            self.assertEqual(tree.children[0].amount, 2)
            self.assertEqual(tree.children[0].children[0].amount, 6)
            base_mats = cat.aggregate_base_materials(tree)
            self.assertEqual(len(base_mats), 1)
            self.assertEqual((base_mats[0][1], base_mats[0][3]), (67, 6))

            # Reverse usage: Metal Scrap #67 is used in Alloy #5001
            used_keys = [r.key for r, _bp in cat.used_in_blueprints[scrap.key]]
            self.assertIn(cat.resolve_item(5001).key, used_keys)

            # Reverse references: Spawn + Vendor point to Railgun #5002
            ref_types = sorted(ref.source_type for ref in cat.references_to[railgun.key])
            self.assertEqual(ref_types, ["NPC 商店", "刷新表"])

            # Cycle protection does not hang
            cyc_tree = cat.build_crafting_tree(cat.resolve_item(6001).key, max_depth=6)
            self.assertTrue(any(ch.is_cycle for node in cyc_tree.children for ch in node.children))

            # Structured attributes & contrast-safe rich-text HTML conversion (Light & Dark)
            groups = dict(structured_attributes(railgun))
            self.assertIn("战斗与伤害", groups)
            self.assertIn("开火模式", groups)
            html_desc = unturned_richtext_to_html("<color=epic>高初速</color><br><script>", dark_mode=False)
            self.assertIn('style="color:#', html_desc)
            self.assertIn("<br>", html_desc)
            self.assertIn("&lt;script&gt;", html_desc)
            dark_crimson = unturned_richtext_to_html("<color=#800000>-0.05 移速</color>", dark_mode=True)
            self.assertNotIn("#800000", dark_crimson)  # automatically lightened for Dark Mode readability

    def test_icon_guid_flat_storage_and_collision_safe_lookup(self):
        from unturned_translator.core.icons import (
            VANILLA_CATEGORY,
            count_saved_icons,
            detect_icon_category,
            find_icon_for_asset,
            icon_save_path,
            index_icons_by_guid,
            item_guid_for_localization,
        )
        from unturned_translator.core.steam import default_icons_save_dir

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            game = root / "Steam" / "steamapps" / "common" / "Unturned"
            ws = root / "Steam" / "steamapps" / "workshop" / "content" / "304930"
            vanilla_item = game / "Bundles" / "Items" / "Guns" / "Eaglefire" / "English.dat"
            ws_item = ws / "2483365750" / "Kuwait" / "Bundles" / "Items" / "Guns" / "Kuwait_Monarchist" / "English.dat"
            for p in (vanilla_item, ws_item):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("Name Test\n", encoding="utf-8")

            guid_a = "11111111222233334444555566667777"
            guid_b = "aaaaaaaabbbbccccddddeeeeffffffff"
            (vanilla_item.parent / "Eaglefire.dat").write_text(f"GUID {guid_a}\nID 5000\n", encoding="utf-8")
            (ws_item.parent / "Kuwait_Monarchist.dat").write_text(
                f"GUID AAAAAAAA-BBBB-CCCC-DDDD-EEEEFFFFFFFF\nID 5000\n", encoding="utf-8"
            )

            self.assertEqual(item_guid_for_localization(vanilla_item), guid_a)
            self.assertEqual(item_guid_for_localization(ws_item), guid_b)
            self.assertEqual(detect_icon_category(vanilla_item, game_root=game, workshop_root=ws), VANILLA_CATEGORY)
            self.assertEqual(detect_icon_category(ws_item), "2483365750")

            # Auto-creating sibling Icons folder next to app
            icons_root = default_icons_save_dir(app_dir=root / "AppBin", create=True)
            self.assertTrue(icons_root.is_dir())

            # Two distinct items sharing ID 5000 get flat, collision-free <guid>.png directly in Icons/
            p_van = icon_save_path(icons_root, asset_guid=guid_a, asset_folder_name="Eaglefire", asset_id=5000)
            p_mod = icon_save_path(icons_root, asset_guid=guid_b, asset_folder_name="Kuwait_Monarchist", asset_id=5000)
            self.assertEqual(p_van, icons_root / f"{guid_a}.png")
            self.assertEqual(p_mod, icons_root / f"{guid_b}.png")
            p_van.write_bytes(b"PNG_VAN")
            p_mod.write_bytes(b"PNG_MOD")

            # Fallback for ancient no-GUID asset stays flat and deterministic
            p_noguid = icon_save_path(
                icons_root, asset_guid="", asset_folder_name="OldItem", asset_id=99, asset_path=ws_item.parent
            )
            self.assertEqual(p_noguid.parent, icons_root)
            self.assertTrue(p_noguid.name.startswith("noguid_OldItem_99_"))

            by_guid = index_icons_by_guid(icons_root)
            self.assertEqual(
                find_icon_for_asset(icons_root, asset_guid=guid_a, asset_id=5000, by_guid=by_guid),
                p_van,
            )
            self.assertEqual(
                find_icon_for_asset(icons_root, asset_guid=guid_b, asset_id=5000, by_guid=by_guid),
                p_mod,
            )
            self.assertEqual(count_saved_icons(icons_root), (2, 2))

    def test_gun_default_attachment_assembly_on_kuwait_sample(self):
        from unturned_translator.core.unity_assets import resolve_asset_preview

        monarchist = (
            Path(__file__).resolve().parent
            / "样本"
            / "Kuwait"
            / "Bundles"
            / "Items"
            / "Guns"
            / "Kuwait_Monarchist"
            / "English.dat"
        )
        if not monarchist.is_file():
            self.skipTest("Local Kuwait sample not present")
        data = resolve_asset_preview(monarchist)
        self.assertIsNotNone(data)
        self.assertEqual(data.kind, "mesh")
        self.assertEqual((data.size_x, data.size_y), (4, 2))
        self.assertIsNotNone(data.icon_camera_mat)
        self.assertIn("Sight #5002", data.assembled_attachments)
        self.assertIn("Magazine #5001", data.assembled_attachments)
        # Bare Monarchist gun is 296 tris; with Sight + Magazine attached it must be strictly larger
        self.assertGreater(data.total_triangles, 296)

    def test_nested_blueprints_and_multi_mod_cross_crafting(self):
        from unturned_translator.core.assets import scan_asset_catalog

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            vanilla = root / "Unturned" / "Bundles"
            mod_a = root / "ModA" / "Bundles"
            mod_b = root / "ModB" / "Bundles"
            for d in (
                vanilla / "Items" / "Supplies" / "Log_Maple",
                vanilla / "Items" / "Tools" / "Saw",
                vanilla / "Items" / "Supplies" / "Plank_Maple",
                vanilla / "Items" / "Barricades" / "Stack_Log_Maple",
                vanilla / "Items" / "Structures" / "Wall_Maple",
                mod_a / "Items" / "Supplies" / "Crystal",
                mod_b / "Items" / "Guns" / "CrystalRifle",
            ):
                d.mkdir(parents=True)

            g_log = "94f9c6aa09c249dfbce4f195c0271b9c"
            g_saw = "fd6bee4579884ee9ad0b729baf423ab1"
            g_plank = "e73a23b102f24520a32ec0b2afaa6157"
            g_stack = "1f943f37293a41b1ada84cb18c4bd706"
            g_wall = "beffddf4ffd442c4a6cc9b938d14b1ca"
            g_crys = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            g_rifle = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

            (vanilla / "Items" / "Supplies" / "Log_Maple" / "Log_Maple.dat").write_text(
                f"GUID {g_log}\nType Supply\nID 39\n", encoding="utf-8"
            )
            (vanilla / "Items" / "Supplies" / "Log_Maple" / "English.dat").write_text("Name Maple Log\n", encoding="utf-8")
            (vanilla / "Items" / "Tools" / "Saw" / "Saw.dat").write_text(
                f"GUID {g_saw}\nType Tool\nID 141\n", encoding="utf-8"
            )
            (vanilla / "Items" / "Tools" / "Saw" / "English.dat").write_text("Name Saw\n", encoding="utf-8")
            (vanilla / "Items" / "Supplies" / "Plank_Maple" / "Plank_Maple.dat").write_text(
                f'GUID {g_plank}\nType Supply\nID 61\nBlueprints\n[\n\t{{\n'
                f'\t\tCategoryTag "cdb2df24b76d4c6e9d8411c940d8337f"\n'
                f'\t\tInputItems\n\t\t[\n\t\t\t{{\n\t\t\t\tID "{g_log}"\n\t\t\t}}\n'
                f'\t\t\t{{\n\t\t\t\tID "{g_saw}"\n\t\t\t\tDelete false\n\t\t\t}}\n\t\t]\n'
                f'\t\tOutputItems this x 3\n\t}}\n]\n',
                encoding="utf-8",
            )
            (vanilla / "Items" / "Supplies" / "Plank_Maple" / "English.dat").write_text("Name Maple Plank\n", encoding="utf-8")
            (vanilla / "Items" / "Barricades" / "Stack_Log_Maple" / "Stack_Log_Maple.dat").write_text(
                f'GUID {g_stack}\nType Barricade\nID 1900\nBlueprints\n[\n'
                f'\t{{\n\t\tInputItems "{g_log} x 12"\n\t\tOutputItems this\n\t}}\n'
                f'\t{{\n\t\tCategoryTag "7ed29f9101ae4523a3b2e389414b7bd9"\n\t\tInputItems this\n\t\tOutputItems "{g_log} x 12"\n\t}}\n]\n',
                encoding="utf-8",
            )
            (vanilla / "Items" / "Barricades" / "Stack_Log_Maple" / "English.dat").write_text("Name Stacked Logs\n", encoding="utf-8")
            (vanilla / "Items" / "Structures" / "Wall_Maple" / "Wall_Maple.dat").write_text(
                f'GUID {g_wall}\nType Structure\nID 33\nBlueprints\n[\n'
                f'\t{{\n\t\tCategoryTag "71d9e182c18b4aad8e87778e4f621995"\n\t\tInputItems "{g_log} x 3"\n\t\tOutputItems this\n\t}}\n'
                f'\t{{\n\t\tInputItems "{g_stack}"\n\t\tOutputItems\n\t\t[\n\t\t\tthis\n\t\t\t"{g_log} x 9"\n\t\t]\n\t}}\n]\n',
                encoding="utf-8",
            )
            (vanilla / "Items" / "Structures" / "Wall_Maple" / "English.dat").write_text("Name Maple Wall\n", encoding="utf-8")

            # ModA crystal + ModB gun crafted from ModA crystal + Vanilla Maple Plank!
            (mod_a / "Items" / "Supplies" / "Crystal" / "Crystal.dat").write_text(
                f"GUID {g_crys}\nType Supply\nID 9101\n", encoding="utf-8"
            )
            (mod_a / "Items" / "Supplies" / "Crystal" / "English.dat").write_text("Name Crystal\n", encoding="utf-8")
            (mod_b / "Items" / "Guns" / "CrystalRifle" / "CrystalRifle.dat").write_text(
                f'GUID {g_rifle}\nType Gun\nID 9201\nBlueprints\n[\n'
                f'\t{{\n\t\tInputItems\n\t\t[\n\t\t\t"{g_crys} x 2"\n\t\t\t"{g_plank} x 6"\n\t\t]\n\t\tOutputItems this\n\t}}\n'
                f'\t{{\n\t\tOperation RepairTargetItem\n\t\tInputItems "{g_crys} x 1"\n\t}}\n]\n',
                encoding="utf-8",
            )
            (mod_b / "Items" / "Guns" / "CrystalRifle" / "English.dat").write_text("Name Crystal Rifle\n", encoding="utf-8")

            cat = scan_asset_catalog([mod_a, mod_b], vanilla_root=root / "Unturned")
            log_rec = cat.resolve_item(39)
            plank_rec = cat.resolve_item(61)
            rifle_rec = cat.resolve_item(9201)
            self.assertIsNotNone(log_rec)
            self.assertIsNotNone(plank_rec)
            self.assertIsNotNone(rifle_rec)

            # Maple Log is a raw leaf material (byproduct refund from Wall_Maple excluded) with 3 used_in targets
            self.assertEqual(cat.craft_producers.get(log_rec.key, []), [])
            used_names = {r.english_name for r, _bp in cat.used_in_blueprints[log_rec.key]}
            self.assertTrue({"Maple Plank", "Stacked Logs", "Maple Wall"}.issubset(used_names))

            # Plank uses Saw as non-consumed Tool (Delete false), NOT as consumable supply
            self.assertEqual(len(plank_rec.blueprints), 1)
            self.assertEqual(plank_rec.blueprints[0].tool_guid, g_saw)
            self.assertEqual(len(plank_rec.blueprints[0].supplies), 1)
            self.assertEqual(plank_rec.blueprints[0].outputs[0].amount, 3)

            # Cross-mod crafting tree: Crystal Rifle (ModB) -> 2 Crystal (ModA) + 6 Maple Plank (Vanilla) -> 2 Maple Log (Vanilla)
            tree = cat.build_crafting_tree(rifle_rec.key, max_depth=5)
            base_by_id = {iid: amt for _r, iid, _lbl, amt in cat.aggregate_base_materials(tree)}
            self.assertEqual(base_by_id[9101], 2)  # 2 Crystals from ModA
            self.assertEqual(base_by_id[39], 2)    # 6 Planks = 2 batches * 1 Log = 2 Logs from Vanilla
            self.assertTrue(rifle_rec.blueprints[1].is_repair)

    def test_asset_catalog_live_localization_refresh_and_updater_version_parsing(self):
        from unturned_translator.core.updater import (
            is_newer_version,
            parse_github_release_payload,
            parse_version_tuple,
        )

        # Semantic version comparisons
        self.assertEqual(parse_version_tuple("v1.6.0"), (1, 6, 0))
        self.assertTrue(is_newer_version("v1.6.1", "1.6.0"))
        self.assertTrue(is_newer_version("v1.10.0", "1.9.9"))
        self.assertFalse(is_newer_version("v1.6.0", "1.6.0"))
        self.assertFalse(is_newer_version("v1.5.9", "1.6.0"))

        payload = {
            "tag_name": "v1.7.0",
            "name": "未转变者汉化 v1.7.0",
            "published_at": "2026-12-22T10:00:00Z",
            "body": "## 更新内容\n- 性能优化\n- 新增更新检测",
            "html_url": "https://github.com/satanichia520-2026/unturned-zh-tool/releases/tag/v1.7.0",
            "assets": [
                {
                    "name": "unturned-zh-tool-v1.7.0.exe",
                    "browser_download_url": "https://github.com/satanichia520-2026/unturned-zh-tool/releases/download/v1.7.0/unturned-zh-tool-v1.7.0.exe",
                }
            ],
        }
        info = parse_github_release_payload(payload, "1.6.0")
        self.assertTrue(info.has_update)
        self.assertEqual(info.latest_version, "1.7.0")
        self.assertEqual(info.published_at, "2026-12-22")
        self.assertTrue(info.download_url.endswith(".exe"))

        # AssetCatalog live localization refresh without rescanning
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            item_dir = root / "Bundles" / "Items" / "Guns" / "Nova"
            item_dir.mkdir(parents=True)
            (item_dir / "Nova.dat").write_text("GUID 11112222333344445555666677778888\nType Gun\nID 9500\n", encoding="utf-8")
            (item_dir / "English.dat").write_text("Name Nova\nDescription Original text.\n", encoding="utf-8")

            cat = scan_asset_catalog(root)
            rec = cat.resolve_item(9500)
            self.assertIsNotNone(rec)
            self.assertEqual(rec.chinese_name, "")
            self.assertIsNone(rec.schinese_dat)

            # Write Schinese.dat externally and refresh just that folder
            (item_dir / "Schinese.dat").write_text("Name 新星步枪\nDescription 最新中文描述。\n", encoding="utf-8")
            updated = cat.refresh_folder_localization(item_dir)
            self.assertEqual(len(updated), 1)
            refreshed = cat.resolve_item(9500)
            self.assertEqual(refreshed.display_name, "新星步枪")
            self.assertEqual(refreshed.chinese_desc, "最新中文描述。")
            self.assertEqual(refreshed.schinese_dat, item_dir / "Schinese.dat")

    def test_unity_material_fast_property_name_and_tex_cache_isolation(self):
        from types import SimpleNamespace
        from PIL import Image
        from unturned_translator.core.unity_assets import _extract_material, clear_bundle_cache

        clear_bundle_cache()

        class _FakeFastPropertyName:
            def __init__(self, name: str) -> None:
                self.name = name

        def _make_renderer(bundle_name: str, cab_name: str, rgba_color: tuple[int, int, int, int], use_fast_prop: bool):
            img = Image.new("RGBA", (4, 4), rgba_color)
            env_obj = SimpleNamespace(path=f"/fake/{bundle_name}")
            bf_obj = SimpleNamespace(name=f"{bundle_name}.unity3d", parent=env_obj)
            af_obj = SimpleNamespace(name=cab_name, parent=bf_obj)
            tex_pptr = SimpleNamespace(
                path_id=3,
                file_id=0,
                assetsfile=af_obj,
                read=lambda: SimpleNamespace(image=img),
            )
            k_col = _FakeFastPropertyName("_Color") if use_fast_prop else "_Color"
            k_tex = _FakeFastPropertyName("_MainTex") if use_fast_prop else "_MainTex"
            props = SimpleNamespace(
                m_Colors=[(k_col, SimpleNamespace(r=0.9, g=0.8, b=0.7, a=1.0))],
                m_TexEnvs=[(k_tex, SimpleNamespace(m_Texture=tex_pptr))],
            )
            mat_pptr = SimpleNamespace(path_id=10, read=lambda: SimpleNamespace(m_SavedProperties=props))
            return SimpleNamespace(m_Materials=[mat_pptr])

        # Two legacy .unity3d bundles BOTH having texture path_id=3 must never collide in _TEX_CACHE,
        # and Unity 5 FastPropertyName keys must still extract _Color and _MainTex cleanly.
        mr_a = _make_renderer("ItemA", "CAB-aaa", (20, 180, 40, 255), use_fast_prop=False)
        mr_b = _make_renderer("ItemB", "CAB-bbb", (200, 30, 30, 255), use_fast_prop=True)

        col_a, rgba_a, size_a = _extract_material(mr_a, 0)
        col_b, rgba_b, size_b = _extract_material(mr_b, 0)

        self.assertEqual(size_a, (4, 4))
        self.assertEqual(size_b, (4, 4))
        self.assertIsNotNone(rgba_a)
        self.assertIsNotNone(rgba_b)
        self.assertNotEqual(rgba_a, rgba_b)
        self.assertEqual(tuple(rgba_a[:3]), (20, 180, 40))
        self.assertEqual(tuple(rgba_b[:3]), (200, 30, 30))
        self.assertAlmostEqual(col_b[0], 0.9, places=3)

    def test_legacy_nodes_dat_v7_deadzone_and_hierarchy_without_locations(self):
        import struct

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            map_dir = root / "LegacyMap"
            (map_dir / "Environment").mkdir(parents=True)
            # Large 4096 (+-2048)
            (map_dir / "Level.dat").write_bytes(bytes([2, 0, 0, 0, 0, 0, 0, 0, 0, 3, 0]))
            # Level.hierarchy exists (e.g. WaterVolumes only), zero LocationDevkitNode entries
            (map_dir / "Level.hierarchy").write_text(
                '"Available_Instance_ID" "10"\n"Items"\n[\n\t{\n\t\t"Type" "SDG.Framework.Water.WaterVolume, Assembly-CSharp"\n\t\t"Instance_ID" "1"\n\t\t"Item" {}\n\t}\n]\n',
                encoding="utf-8",
            )
            # Nodes.dat version 7: 1 Location + 1 Deadzone (4B radius + 1B deadzone_type) + 1 Location
            buf = bytearray([7, 3])
            name1 = b"Lamia"
            buf += struct.pack("<fffB", 52.0, 20.0, -1180.0, 0) + bytes([len(name1)]) + name1
            buf += struct.pack("<fffB", -500.0, 10.0, 400.0, 4) + struct.pack("<fB", 1.0, 0)
            name2 = b"Kamena Vourla Beach"
            buf += struct.pack("<fffB", 1265.0, 15.0, -1536.0, 0) + bytes([len(name2)]) + name2
            (map_dir / "Environment" / "Nodes.dat").write_bytes(bytes(buf))

            doc = load_map_locations(map_dir)
            self.assertTrue(doc.nodes_dat_parsed)
            self.assertEqual(doc.nodes_dat_version, 7)
            self.assertEqual(len(doc.nodes), 2)
            self.assertEqual(doc.main_count, 2)
            self.assertEqual([n.name for n in doc.nodes], ["Lamia", "Kamena Vourla Beach"])
            self.assertEqual(doc.nodes[1].dat_key, "Kamena_Vourla_Beach")

    def test_required_tokens_allows_prose_angle_brackets_and_reports_exact_tag_diff(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            english = root / "English.dat"
            english.write_text(
                "Interactability_Text_Line_1 Status: <REDACTED> by <color=#FF69B4>Command</color> at <location> ({0}).\n",
                encoding="utf-8",
            )
            # Translating <REDACTED> -> 【已涂黑】 or <已涂黑>, using lowercase hex color, and adding <br> must succeed
            ok_preview = preview_save(
                english,
                {
                    "interactability_text_line_1": "状态：【已涂黑】，由 <color=#ff69b4>指挥部</color> 于 <location> 发布（{0}）。<br><备注>",
                },
            )
            self.assertEqual(ok_preview.translated_keys, 1)

            # Dropping a genuine tag (<location>) still raises a clear plain-text diff showing exact tags
            with self.assertRaises(ValueError) as ctx:
                preview_save(
                    english,
                    {"interactability_text_line_1": "状态：<color=#FF69B4>指挥部</color>（{0}）。"},
                )
            msg = str(ctx.exception)
            self.assertIn("Interactability_Text_Line_1", msg)
            self.assertIn("<location>", msg)
            self.assertIn("英文原文包含", msg)
            self.assertIn("当前译文包含", msg)

    def test_grouped_json_split_export_tolerant_ai_import_and_map_location_json(self):
        import json

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / "mod"
            (ws / "Items" / "Gun").mkdir(parents=True)
            (ws / "Items" / "Food").mkdir(parents=True)
            (ws / "NPCs" / "Talk").mkdir(parents=True)

            (ws / "Items" / "Gun" / "Gun.dat").write_text("ID 5000\nType Gun\n", encoding="utf-8")
            (ws / "Items" / "Gun" / "English.dat").write_text(
                "Name Ranger {0}\nDescription <color=rare>Good</color> rifle.\n",
                encoding="utf-8",
            )
            (ws / "Items" / "Food" / "English.dat").write_text("Name Apple\nDescription Fresh.\n", encoding="utf-8")
            (ws / "Items" / "Food" / "Schinese.dat").write_text("Name 苹果\nDescription 新鲜。\n", encoding="utf-8")
            (ws / "NPCs" / "Talk" / "English.dat").write_text(
                "Message_0 Hello <name_char>!\nResponse_0 Hi!\n",
                encoding="utf-8",
            )

            entries = scan_workshop_entries(ws)
            # Split with max 2 entries/part -> 3 files (2 entries each) must split cleanly into 3 parts, never splitting a file
            res = export_entries_to_json(
                entries,
                root / "out.json",
                row_filter="all",
                include_rules=True,
                include_item_id=True,
                split_max_entries=2,
            )
            self.assertEqual(res.file_count, 3)
            self.assertEqual(res.entry_count, 6)
            self.assertEqual(len(res.output_paths), 3)

            part1 = json.loads(res.output_paths[0].read_text(encoding="utf-8"))
            self.assertEqual(part1["format"], JSON_FORMAT_VERSION)
            self.assertIn("ai_instructions", part1)
            self.assertIn("strict_rules", part1["ai_instructions"])
            self.assertEqual(part1["part"]["total"], 3)

            # Simulate AI translating all 3 parts, including markdown ```json fence + trailing comma on part 1,
            # a real newline error on one entry, and a tag mismatch on another
            p_gun = next(p for p in res.output_paths if "Gun" in p.read_text(encoding="utf-8"))
            p_npc = next(p for p in res.output_paths if "Talk" in p.read_text(encoding="utf-8"))
            p_food = next(p for p in res.output_paths if "Food" in p.read_text(encoding="utf-8"))

            d_gun = json.loads(p_gun.read_text(encoding="utf-8"))
            self.assertEqual(d_gun["files"][0]["item_id"], "5000")
            d_gun["files"][0]["entries"]["Name"]["zh"] = "俄制步枪 {0}"
            d_gun["files"][0]["entries"]["Description"]["zh"] = "<color=rare>优质</color>步枪。<br>精准可靠。"
            # Wrap in ```json fence and add a trailing comma to test AI tolerance
            fenced = "```json\n" + json.dumps(d_gun, ensure_ascii=False, indent=2).replace('"精准可靠。"', '"精准可靠。"') + "\n```"
            p_gun.write_text(fenced.replace('"\n    }\n  ]\n}', '",\n    }\n  ]\n}'), encoding="utf-8")

            d_npc = json.loads(p_npc.read_text(encoding="utf-8"))
            d_npc["files"][0]["entries"]["Message_0"]["zh"] = "你好 <name_char>！"
            d_npc["files"][0]["entries"]["Response_0"]["zh"] = "第一行\n第二行"  # real newline -> flagged error
            p_npc.write_text(json.dumps(d_npc, ensure_ascii=False, indent=2), encoding="utf-8")

            d_food = json.loads(p_food.read_text(encoding="utf-8"))
            d_food["files"][0]["entries"]["Name"]["zh"] = "红苹果"
            p_food.write_text(json.dumps(d_food, ensure_ascii=False, indent=2), encoding="utf-8")

            # Import all 3 parts at once with overwrite=False -> Food unchanged, Gun updated, NPC Message_0 updated + Response_0 error
            plan = plan_json_import(ws, list(res.output_paths), overwrite_existing_values=False)
            self.assertEqual(len(plan.errors), 1)
            self.assertIn("真实换行", plan.errors[0])
            self.assertEqual(len(plan.file_plans), 2)  # Gun + NPC

            written, failed = apply_json_import(plan)
            self.assertEqual((written, failed), (2, []))
            self.assertEqual(read_dat(ws / "Items" / "Gun" / "Schinese.dat").by_key()["name"].value, "俄制步枪 {0}")
            self.assertEqual(read_dat(ws / "Items" / "Food" / "Schinese.dat").by_key()["name"].value, "苹果")
            self.assertEqual(read_dat(ws / "NPCs" / "Talk" / "Schinese.dat").by_key()["message_0"].value, "你好 <name_char>！")

            # Map locations JSON roundtrip with markdown fence tolerance
            map_dir = root / "SampleMap"
            map_dir.mkdir()
            (map_dir / "Level.dat").write_bytes(bytes([2, 0, 0, 0, 0, 0, 0, 0, 0, 3, 0]))
            (map_dir / "Level.hierarchy").write_text(
                '"Available_Instance_ID" "10"\r\n'
                '"Items"\r\n[\r\n\t{\r\n'
                '\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\r\n'
                '\t\t"Instance_ID" "1"\r\n'
                '\t\t"Item"\r\n\t\t{\r\n'
                '\t\t\t"Position"\r\n\t\t\t{\r\n'
                '\t\t\t\t"X" "100.0"\r\n\t\t\t\t"Y" "20.0"\r\n\t\t\t\t"Z" "-200.0"\r\n'
                '\t\t\t}\r\n'
                '\t\t\t"LocationName" "Redgrove Airfield"\r\n'
                '\t\t\t"IsVisibleOnMap" "true"\r\n'
                '\t\t}\r\n\t}\r\n]\r\n',
                encoding="utf-8",
            )
            doc = load_map_locations(map_dir)
            cnt, loc_json = export_map_locations_to_json(doc, root / "locs.json")
            self.assertEqual(cnt, 1)
            loc_payload = json.loads(loc_json.read_text(encoding="utf-8"))
            self.assertIn("ai_instructions", loc_payload)
            loc_payload["locations"][0]["zh"] = "红林机场"
            loc_json.write_text("```json\n" + json.dumps(loc_payload, ensure_ascii=False, indent=2) + "\n```", encoding="utf-8")
            parsed_locs = read_map_locations_from_json(loc_json)
            self.assertEqual(parsed_locs, {"Redgrove_Airfield": "红林机场"})

    def test_diagnostics_report_sanitization_hints_and_duplicate_key_line_numbers(self):
        from unturned_translator.core.diagnostics import (
            build_diagnostic_report,
            export_diagnostic_log,
            log_error,
            sanitize_paths_for_report,
            suggest_troubleshooting_hint,
        )

        # Duplicate keys include exact line numbers
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            en = root / "English.dat"
            en.write_text("Name First\nDescription Text\nName Second\n", encoding="utf-8")
            doc = read_dat(en)
            self.assertIn("第 1、3 行", doc.duplicate_key_details())
            with self.assertRaisesRegex(ValueError, "第 1、3 行"):
                preview_save(en, {"name": "测试"})

            # Path sanitization masks OS usernames
            masked = sanitize_paths_for_report(r"文件位于 C:\Users\TestUser\Desktop\Mod\English.dat")
            self.assertNotIn("TestUser", masked)
            self.assertIn(r"C:\Users\<USER>\Desktop\Mod\English.dat", masked)

            # Hints match common error types
            self.assertIn("<br>", suggest_troubleshooting_hint("占位符或格式标记不一致"))
            self.assertIn("UTF-8", suggest_troubleshooting_hint("不是有效的 UTF-8 文件"))
            self.assertIn("JSON", suggest_troubleshooting_hint("不是合法的 JSON"))

            # Build and export .log file
            log_error("UnitTest", "模拟异常测试")
            report = build_diagnostic_report(
                title="无法保存 Schinese.dat",
                summary="占位符或格式标记不一致（允许自由使用 <br>）：Name（第 1 行）",
                context={"路径": r"C:\Users\SecretName\Mod\English.dat"},
                tb_text="ValueError: test traceback",
                sanitize=True,
            )
            self.assertNotIn("SecretName", report)
            self.assertIn("C:\\Users\\<USER>\\Mod\\English.dat", report)
            self.assertIn("ValueError: test traceback", report)
            self.assertIn("最近运行日志", report)

            out = export_diagnostic_log(root / "diag_out", report)
            self.assertEqual(out.suffix, ".log")
            self.assertEqual(out.read_text(encoding="utf-8"), report)

    def test_transfer_changed_or_added_json_and_unified_strict_newline_policy(self):
        import json

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old_dir = root / "old"
            new_dir = root / "new"
            (old_dir / "ItemA").mkdir(parents=True)
            (new_dir / "ItemA").mkdir(parents=True)
            (old_dir / "ItemA" / "English.dat").write_text("Name Rifle\nDescription Old desc.\n", encoding="utf-8")
            (old_dir / "ItemA" / "Schinese.dat").write_text("Name 步枪\nDescription 旧描述。\n", encoding="utf-8")
            (new_dir / "ItemA" / "English.dat").write_text(
                "Name Rifle\nDescription New desc.\nExtra Added line.\n",
                encoding="utf-8",
            )

            diffs = compare_folders(old_dir, new_dir)
            diff_map = {d.new_path: d for d in diffs if d.new_path is not None}
            entries = scan_workshop_entries(new_dir)

            # Both JSON and Excel must export changed_or_added without KeyChange.MODIFIED crash
            jres = export_entries_to_json(
                entries,
                root / "delta.json",
                row_filter="changed_or_added",
                differences=diff_map,
            )
            payload = json.loads(jres.primary_path.read_text(encoding="utf-8"))
            keys_json = set(payload["files"][0]["entries"].keys())
            self.assertEqual(keys_json, {"Description", "Extra"})

            xsum = export_entries_to_xlsx(
                entries,
                root / "delta.xlsx",
                columns=["relative_path", "key", "english", "chinese", "entry_status"],
                row_filter="changed_or_added",
                review_differences=diff_map,
            )
            self.assertEqual(xsum.row_count, 2)

            # Strict unified single-line policy: real newlines rejected in BOTH Excel and JSON
            bad_xlsx = root / "bad_nl.xlsx"
            write_xlsx(bad_xlsx, ["相对路径", "键名", "中文译文"], [["ItemA/English.dat", "Description", "第一行\n第二行"]])
            xplan = plan_xlsx_import(new_dir, bad_xlsx)
            self.assertEqual(len(xplan.file_plans), 0)
            self.assertTrue(any("<br>" in err for err in xplan.errors))

            payload["files"][0]["entries"]["Description"]["zh"] = "第一行\n第二行"
            bad_json = root / "bad_nl.json"
            bad_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            jplan = plan_json_import(new_dir, bad_json)
            self.assertEqual(len(jplan.file_plans), 0)
            self.assertTrue(any("<br>" in err for err in jplan.errors))

    def test_asset_record_is_visual_includes_nature_and_streamer_headless_adapter(self):
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication
        from unturned_translator.asset_media import AssetMediaStreamer, IconLibrary
        from unturned_translator.core.assets import scan_asset_catalog

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            mod = root / "TestMod"
            icons_dir = root / "Icons"
            icons_dir.mkdir()

            def _mk(rel: str, dat_name: str, dat_txt: str, en_txt: str) -> None:
                d = mod / rel
                d.mkdir(parents=True, exist_ok=True)
                (d / dat_name).write_text(dat_txt, encoding="utf-8")
                (d / "English.dat").write_text(en_txt, encoding="utf-8")

            _mk("Bundles/Items/Guns/Rifle", "Rifle.dat", "GUID 11111111111111111111111111111111\nType Gun\nID 101\n", "Name Rifle\n")
            _mk("Bundles/Resources/Palm", "Palm.dat", "GUID 22222222222222222222222222222222\nType Resource\nID 102\n", "Name Palm Tree\n")
            _mk("Bundles/Animals/Deer", "Deer.dat", "GUID 33333333333333333333333333333333\nType Animal\nID 103\n", "Name Deer\n")
            _mk("Bundles/NPCs/Talk", "Talk.dat", "GUID 44444444444444444444444444444444\nType Dialogue\nID 104\n", "Message_0 Hi\n")

            cat = scan_asset_catalog([mod])
            by_id = {r.asset_id: r for r in cat.records}
            self.assertTrue(by_id[101].is_visual)
            self.assertTrue(by_id[102].is_visual)  # nature/resource must be visual!
            self.assertTrue(by_id[103].is_visual)  # nature/animal must be visual!
            self.assertFalse(by_id[104].is_visual)  # dialogue is not 3D-renderable

            class _StubBackend:
                def __init__(self) -> None:
                    self.saved_paths: list[Path] = []

                def is_available(self) -> bool:
                    return True

                def render_prepared_batch(self, prepared_list):
                    imgs = []
                    for _ in prepared_list:
                        im = QImage(16, 16, QImage.Format.Format_RGBA8888)
                        im.fill(0xFF00AAFF)
                        imgs.append(im)
                    return imgs

                def render_prepared_and_queue_save(self, prepared, dest_path, *, on_saved=None):
                    return self.render_prepared_batch([prepared])[0]

                def queue_save(self, img, dest_path, *, on_saved=None):
                    self.saved_paths.append(dest_path)

                def flush_saves(self, timeout=3.0):
                    pass

            backend = _StubBackend()
            lib = IconLibrary(icons_dir)
            rec_icons: dict[str, Path] = {}
            rendered_keys: list[str] = []
            done_flag = [False]

            streamer = AssetMediaStreamer(
                renderer=backend,
                extract_fn=lambda *a, **kw: object(),
                prepare_fn=lambda data: object(),
                tick_ms=10,
                batch_size=4,
            )
            streamer.icon_rendered.connect(lambda k, p, _im: rendered_keys.append(k))
            streamer.stream_finished.connect(lambda _saved, _cancelled: done_flag.__setitem__(0, True))

            queued = streamer.start(
                cat,
                list(cat.records),
                lib,
                rec_icons,
                visible_keys=[by_id[102].key],
            )
            self.assertEqual(queued, 3)  # Gun + Resource + Animal (Dialogue excluded)

            import time
            deadline = time.monotonic() + 5.0
            while not done_flag[0] and time.monotonic() < deadline:
                QCoreApplication.processEvents()
                time.sleep(0.01)

            self.assertTrue(done_flag[0])
            self.assertEqual(len(rendered_keys), 3)
            self.assertEqual(rendered_keys[0], by_id[102].key)  # visible Palm Tree prioritized first!
            self.assertEqual(len(backend.saved_paths), 3)
            streamer.stop(wait=True)

    def test_app_preferences_centralized_keys_legacy_migration_and_signals(self):
        from PySide6.QtCore import QSettings
        from unturned_translator.preferences import AppPreferences
        from unturned_translator.ui_style import ThemeConfig

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ini = root / "prefs.ini"
            qs = QSettings(str(ini), QSettings.Format.IniFormat)
            legacy_icons = root / "LegacyIcons"
            legacy_icons.mkdir()
            qs.setValue("manual/icons", str(legacy_icons))
            qs.setValue("prefs/auto_scan", "false")
            qs.sync()

            prefs = AppPreferences(qs)
            self.assertFalse(prefs.auto_scan_enabled())
            self.assertEqual(prefs.icons_dir(), legacy_icons)
            self.assertEqual(str(qs.value("paths/icons_dir", "")), str(legacy_icons))

            events: list[str] = []
            prefs.theme_changed.connect(lambda: events.append("theme"))
            prefs.preview_changed.connect(lambda: events.append("preview"))
            prefs.browser_prefs_changed.connect(lambda: events.append("browser"))
            prefs.shortcuts_changed.connect(lambda: events.append("shortcuts"))

            prefs.set_theme(ThemeConfig(mode="dark", accent="#0078d4", font_size=12))
            self.assertEqual(prefs.theme().font_size, 12)
            prefs.set_preview_toggles(False, True)
            self.assertFalse(prefs.preview_3d_enabled())
            self.assertTrue(prefs.preview_icons_enabled())
            prefs.set_browser_card_size("large")
            self.assertEqual(prefs.browser_card_size(), "large")
            prefs.set_shortcut("global.save", "Ctrl+Alt+S")
            self.assertEqual(prefs.shortcuts()["global.save"], "Ctrl+Alt+S")
            prefs.reset_shortcuts()
            self.assertEqual(prefs.shortcuts()["global.save"], "Ctrl+S")
            self.assertEqual(events, ["theme", "preview", "browser", "shortcuts", "shortcuts"])

    def test_single_pass_compare_and_inspect_and_parallel_map_ordered(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old, new = root / "old", root / "new"
            (old / "Same").mkdir(parents=True)
            (new / "Same").mkdir(parents=True)
            (old / "Same" / "English.dat").write_text("Name Apple\n", encoding="utf-8")
            (old / "Same" / "Schinese.dat").write_text("Name 苹果\n", encoding="utf-8")
            (new / "Same" / "English.dat").write_text("Name Apple\n", encoding="utf-8")

            (old / "Mod").mkdir(parents=True)
            (new / "Mod").mkdir(parents=True)
            (old / "Mod" / "English.dat").write_text("Name Gun\nDescription V1\n", encoding="utf-8")
            (new / "Mod" / "English.dat").write_text("Name Gun\nDescription V2\nExtra New\n", encoding="utf-8")

            (new / "Added").mkdir(parents=True)
            (new / "Added" / "English.dat").write_text("Name Fresh\n", encoding="utf-8")

            (old / "Deleted").mkdir(parents=True)
            (old / "Deleted" / "English.dat").write_text("Name Gone\n", encoding="utf-8")

            (old / "BadUtf8").mkdir(parents=True)
            (new / "BadUtf8").mkdir(parents=True)
            (old / "BadUtf8" / "English.dat").write_bytes(b"\xff\xfeName Broken\n")
            (new / "BadUtf8" / "English.dat").write_bytes(b"\xff\xfeName Broken\n")

            inspections = compare_and_inspect_folders(old, new)
            by_name = {i.difference.relative_path.parent.name: i for i in inspections}
            self.assertEqual(by_name["Same"].action, RecommendedAction.DIRECT_COPY)
            self.assertTrue(by_name["Same"].can_direct_copy)
            self.assertEqual(by_name["Mod"].action, RecommendedAction.TRANSLATE_MODIFIED)
            self.assertEqual((by_name["Mod"].changed_keys, by_name["Mod"].added_keys), (1, 1))
            self.assertEqual(by_name["Added"].action, RecommendedAction.TRANSLATE_ADDED)
            self.assertEqual(by_name["Deleted"].action, RecommendedAction.DELETED)
            self.assertEqual(by_name["BadUtf8"].action, RecommendedAction.NEEDS_CHECK)
            self.assertIn("UTF-8", by_name["BadUtf8"].issue or "")

            # Zero-rehash direct_copy_candidates directly accepts ComparisonInspection sequence
            cands = direct_copy_candidates(inspections)
            self.assertEqual([c.relative_path.parent.name for c in cands], ["Same"])

            # Single-file single-pass compare
            single = compare_and_inspect_files(old / "Same" / "English.dat", new / "Same" / "English.dat")
            self.assertEqual(single.action, RecommendedAction.DIRECT_COPY)

            # Key-level diff lives in unified core.comparison
            kdiffs = compare_keys(old / "Mod" / "English.dat", new / "Mod" / "English.dat")
            self.assertEqual({k.key: k.change for k in kdiffs}, {
                "Name": KeyChange.UNCHANGED,
                "Description": KeyChange.CHANGED,
                "Extra": KeyChange.ADDED,
            })

        # Shared parallel_map_ordered preserves order, reports progress, and respects cancellation
        progress_seen: list[tuple[int, int]] = []
        values = list(range(80))
        squared = parallel_map_ordered(
            values,
            lambda x: x * x,
            threshold=16,
            chunk_size=10,
            progress_cb=lambda d, t, _m: progress_seen.append((d, t)),
        )
        self.assertEqual(squared, [x * x for x in values])
        self.assertTrue(progress_seen)
        self.assertEqual(progress_seen[-1], (80, 80))

        with self.assertRaises(OperationCancelled):
            parallel_map_ordered(
                values,
                lambda x: x,
                threshold=16,
                chunk_size=10,
                cancel_check=lambda: True,
                cancel_message="测试取消",
            )

    def test_background_task_runner_per_task_traceback_and_latest_wins(self):
        import threading
        import time
        from PySide6.QtWidgets import QApplication
        from unturned_translator.async_worker import BackgroundTaskRunner

        _app = QApplication.instance() or QApplication([])
        r1 = BackgroundTaskRunner()
        r2 = BackgroundTaskRunner()
        err1: list[tuple[str, str]] = []
        err2: list[tuple[str, str]] = []
        barrier = threading.Barrier(2)

        def _boom_a(_p, _c):
            barrier.wait(timeout=3)
            raise RuntimeError("UNIQUE_BOOM_ALPHA")

        def _boom_b(_p, _c):
            barrier.wait(timeout=3)
            raise ValueError("UNIQUE_BOOM_BETA")

        self.assertTrue(r1.start(_boom_a, on_failed=lambda m, tb: err1.append((m, tb))))
        self.assertTrue(r2.start(_boom_b, on_failed=lambda m, tb: err2.append((m, tb))))
        self.assertTrue(r1.wait_until_idle(5000))
        self.assertTrue(r2.wait_until_idle(5000))
        self.assertEqual(len(err1), 1)
        self.assertEqual(len(err2), 1)
        self.assertIn("UNIQUE_BOOM_ALPHA", err1[0][1])
        self.assertNotIn("UNIQUE_BOOM_BETA", err1[0][1])
        self.assertIn("UNIQUE_BOOM_BETA", err2[0][1])
        self.assertNotIn("UNIQUE_BOOM_ALPHA", err2[0][1])

        # Default reject mode blocks double-start; latest_wins supersedes stale run cleanly
        r3 = BackgroundTaskRunner()
        gate = threading.Event()
        delivered: list[str] = []

        def _slow(_p, cancel_check):
            for _ in range(40):
                if cancel_check():
                    raise OperationCancelled("cancelled")
                if gate.wait(0.01):
                    break
            return "stale"

        self.assertTrue(r3.start(_slow, on_finished=delivered.append))
        self.assertFalse(r3.start(lambda _p, _c: "blocked", on_finished=delivered.append, mode="reject"))
        self.assertTrue(r3.start(lambda _p, _c: "fresh", on_finished=delivered.append, mode="latest_wins"))
        gate.set()
        self.assertTrue(r3.wait_until_idle(5000))
        r3.stop_and_wait(2000)
        self.assertEqual(delivered, ["fresh"])

    def test_map_cartography_volume_projection_rotation_classification_and_insane_border(self):
        import math
        from unturned_translator.core.map_locations import load_map_locations, read_level_size

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # 1. ADZ-like Insane map with offset non-square CartographyVolume
            adz = root / "ADZ_Repro"
            adz.mkdir()
            (adz / "Level.dat").write_bytes(bytes([2, 0, 0, 0, 0, 0, 0, 0, 0, 4]))  # Insane (8192)
            (adz / "Level.hierarchy").write_text(
                '"Available_Instance_ID" "500"\n"Items"\n[\n'
                '\t{\n\t\t"Type" "SDG.Unturned.CartographyVolume, Assembly-CSharp"\n\t\t"Instance_ID" "448"\n'
                '\t\t"Item"\n\t\t{\n'
                '\t\t\t"Position" { "X" "-208.4522" "Y" "-325.518" "Z" "-347.2644" }\n'
                '\t\t\t"Rotation" { "X" "0" "Y" "0" "Z" "0" "W" "1" }\n'
                '\t\t\t"Scale" { "X" "2334.682" "Y" "1791.001" "Z" "2675.266" }\n'
                '\t\t\t"Shape" "Box"\n\t\t}\n\t}\n'
                '\t{\n\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\n\t\t"Instance_ID" "1"\n'
                '\t\t"Item"\n\t\t{\n\t\t\t"Position" { "X" "690.2" "Y" "67.3" "Z" "-1226.1" }\n'
                '\t\t\t"LocationName" "Airfield"\n\t\t\t"IsVisibleOnMap" "true"\n\t\t}\n\t}\n'
                '\t{\n\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\n\t\t"Instance_ID" "2"\n'
                '\t\t"Item"\n\t\t{\n\t\t\t"Position" { "X" "-384.1" "Y" "50.0" "Z" "1217.1" }\n'
                '\t\t\t"LocationName" "Spectator"\n\t\t\t"IsVisibleOnMap" "true"\n\t\t}\n\t}\n'
                ']\n',
                encoding="utf-8",
            )
            doc = load_map_locations(adz)
            self.assertIsNotNone(doc.cartography_volume)
            self.assertEqual(doc.map_size.border, 128)

            by_name = {n.name: n for n in doc.nodes}
            # Airfield sits near bottom-right of CartographyVolume (~0.885, ~0.828), NOT cramped near center!
            u_air, v_air = doc.project_world_to_uv(
                by_name["Airfield"].position[0],
                by_name["Airfield"].position[2],
                by_name["Airfield"].position[1],
            )
            self.assertAlmostEqual(u_air, 0.8849, places=3)
            self.assertAlmostEqual(v_air, 0.8285, places=3)
            # Round-trip DeprojectMapToWorld matches original world XZ
            rx, rz = doc.deproject_uv_to_world_xz(u_air, v_air)
            self.assertAlmostEqual(rx, 690.2, places=2)
            self.assertAlmostEqual(rz, -1226.1, places=2)

            # Airfield is inside CartographyVolume -> MAIN_MAP; Spectator (v=-0.085) is outside -> OTHER
            self.assertEqual(by_name["Airfield"].category, LocationCategory.MAIN_MAP)
            self.assertEqual(by_name["Spectator"].category, LocationCategory.OTHER)

            # 2. Rotated CartographyVolume (+90 deg around Y): local +X points world -Z, local +Z points world +X
            rot_map = root / "RotMap"
            rot_map.mkdir()
            s = math.sqrt(0.5)
            (rot_map / "Level.hierarchy").write_text(
                '"Items"\n[\n'
                '\t{\n\t\t"Type" "SDG.Unturned.CartographyVolume, Assembly-CSharp"\n\t\t"Instance_ID" "1"\n'
                '\t\t"Item"\n\t\t{\n'
                '\t\t\t"Position" { "X" "100" "Y" "0" "Z" "200" }\n'
                f'\t\t\t"Rotation" {{ "X" "0" "Y" "{s:.8f}" "Z" "0" "W" "{s:.8f}" }}\n'
                '\t\t\t"Scale" { "X" "1000" "Y" "100" "Z" "2000" }\n'
                '\t\t}\n\t}\n]\n',
                encoding="utf-8",
            )
            rdoc = load_map_locations(rot_map)
            # World point at center + (500, 0, 0) lies along rotated local +Z (distance 500 / scale 2000 = +0.25) -> u=0.5, v=0.25
            ru, rv = rdoc.project_world_to_uv(600.0, 200.0)
            self.assertAlmostEqual(ru, 0.5, places=4)
            self.assertAlmostEqual(rv, 0.25, places=4)
            wx, wz = rdoc.deproject_uv_to_world_xz(ru, rv)
            self.assertAlmostEqual(wx, 600.0, places=2)
            self.assertAlmostEqual(wz, 200.0, places=2)

            # 3. Legacy Insane map without CartographyVolume uses exact border=128 (span = 8192 - 256 = 7936)
            legacy_insane = root / "LegacyInsane"
            legacy_insane.mkdir()
            (legacy_insane / "Level.dat").write_bytes(bytes([2, 0, 0, 0, 0, 0, 0, 0, 0, 4]))
            (legacy_insane / "Level.hierarchy").write_text('"Items"\n[\n]\n', encoding="utf-8")
            self.assertEqual(read_level_size(legacy_insane / "Level.dat").border, 128)
            ldoc = load_map_locations(legacy_insane)
            lu, lv = ldoc.project_world_to_uv(3968.0, 0.0)
            self.assertAlmostEqual(lu, 1.0, places=4)
            self.assertAlmostEqual(lv, 0.5, places=4)


if __name__ == "__main__":
    unittest.main()
