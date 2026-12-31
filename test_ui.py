import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QTabWidget

from unturned_translator.app import MainWindow
from unturned_translator.comparison_page import ComparisonPage
from unturned_translator.core.dat import read_dat
from unturned_translator.core.map_locations import load_map_locations
from unturned_translator.manual_page import ManualPage
from unturned_translator.map_locations_page import MapLocationsPage
from unturned_translator.settings_page import SettingsPage
from unturned_translator.ui_style import ThemeConfig, get_active_theme, load_theme_config
from unturned_translator.workshop_dialogs import ClearChineseDialog, SchinesePackExportDialog
from unturned_translator.workshop_page import WorkshopPage


class WorkflowUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_workshop_folder_tree_filter_and_jump_to_manual_partial_save(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / "workshop"
            (ws / "Items" / "Guns" / "Rifle").mkdir(parents=True)
            (ws / "NPCs" / "Talk").mkdir(parents=True)
            (ws / "Items" / "Guns" / "Rifle" / "English.dat").write_text(
                "Name Rifle\nDescription Good rifle.\n", encoding="utf-8"
            )
            (ws / "NPCs" / "Talk" / "English.dat").write_text("Message_0 Hello\n", encoding="utf-8")
            (ws / "NPCs" / "Talk" / "Schinese.dat").write_text("Message_0 Hello\n", encoding="utf-8")

            settings = QSettings(str(root / "state.ini"), QSettings.Format.IniFormat)
            tabs = QTabWidget()
            manual = ManualPage(settings=settings)
            batch = WorkshopPage(settings=settings)
            batch.open_manual_requested.connect(
                lambda items, rlabel, qtitle: tabs.setCurrentWidget(manual)
                if manual.open_queue(items, current_index=0, root_label=rlabel, queue_title=qtitle)
                else None
            )
            manual.file_saved.connect(batch.refresh_saved_file)
            tabs.addTab(batch, "批量处理")
            tabs.addTab(manual, "人工汉化")

            batch.workshop_path.setText(str(ws))
            batch.scan()
            self.assertTrue(batch.wait_for_scan())
            self.assertEqual(batch.table.rowCount(), 2)

            # Filter to untranslated placeholder -> only NPCs/Talk
            batch.status_filter.setCurrentIndex(batch.status_filter.findData("untranslated_placeholder"))
            self.assertEqual(batch.table.rowCount(), 1)
            self.assertIn("Talk", batch.table.item(0, 1).text())

            # Reset filter & select Items folder in tree -> only Rifle shown
            batch.status_filter.setCurrentIndex(0)
            root_node = batch.folder_tree.topLevelItem(0)
            items_node = next(
                root_node.child(i) for i in range(root_node.childCount()) if root_node.child(i).text(0).startswith("Items")
            )
            batch.folder_tree.setCurrentItem(items_node)
            self.assertEqual(batch.table.rowCount(), 1)
            self.assertIn("Rifle", batch.table.item(0, 1).text())

            # Click col 0 to check and jump to manual page
            batch.show()
            self.app.processEvents()
            rect = batch.table.visualItemRect(batch.table.item(0, 0))
            QTest.mouseClick(batch.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
            self.assertEqual(batch.table.item(0, 0).checkState(), Qt.CheckState.Checked)

            batch.open_in_manual()
            self.assertIs(tabs.currentWidget(), manual)
            # Partial save (Plan A): fill only Name, leave Description empty
            manual.entries.setCurrentCell(0, 0)
            manual.translation_text.setPlainText("步枪")
            self.assertTrue(manual.save_current())
            saved = read_dat(ws / "Items" / "Guns" / "Rifle" / "Schinese.dat")
            self.assertEqual(list(saved.by_key()), ["name"])
            self.assertEqual(saved.by_key()["name"].value, "步枪")

            # Batch table automatically refreshed to 部分翻译 (1/2)
            self.assertEqual(batch.table.item(0, 2).text(), "部分翻译")
            self.assertEqual(batch.table.item(0, 3).text(), "1/2")

            batch.close()
            manual.close()

    def test_comparison_copy_and_route_to_batch_tree_and_manual(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old, new = root / "old", root / "new"
            for rel, old_en, old_zh, new_en, new_zh in (
                ("Items/Same", "Name Apple\n", "Name 苹果\n", "Name Apple\n", None),
                ("Objects/Placeholder", "Name Decal\n", "Name Decal\n", "Name Decal\n", None),
                (
                    "Items/Mod",
                    "Name Gun\nDescription Old 12g\n",
                    "Name 牛鲨\nDescription 旧12号\n",
                    "Name Gun\nDescription New 20g\n",
                    "Name 公牛鲨\nDescription 新版12号\n",
                ),
                ("NPCs/Added", None, None, "Message_0 Hi\n", None),
            ):
                if old_en is not None:
                    (old / rel).mkdir(parents=True, exist_ok=True)
                    (old / rel / "English.dat").write_text(old_en, encoding="utf-8")
                if old_zh is not None:
                    (old / rel).mkdir(parents=True, exist_ok=True)
                    (old / rel / "Schinese.dat").write_text(old_zh, encoding="utf-8")
                (new / rel).mkdir(parents=True, exist_ok=True)
                (new / rel / "English.dat").write_text(new_en, encoding="utf-8")
                if new_zh is not None:
                    (new / rel / "Schinese.dat").write_text(new_zh, encoding="utf-8")

            settings = QSettings(str(root / "ui.ini"), QSettings.Format.IniFormat)
            tabs = QTabWidget()
            manual = ManualPage(settings=settings)
            batch = WorkshopPage(settings=settings)
            compare = ComparisonPage(settings=settings)
            compare.open_manual_requested.connect(
                lambda items, rlabel, qtitle: tabs.setCurrentWidget(manual)
                if manual.open_queue(items, current_index=0, root_label=rlabel, queue_title=qtitle)
                else None
            )
            compare.send_to_workshop_requested.connect(
                lambda nroot, diffs, note: tabs.setCurrentWidget(batch)
                if batch.load_comparison_items(nroot, diffs, summary_note=note)
                else None
            )
            tabs.addTab(batch, "批量处理")
            tabs.addTab(manual, "人工汉化")
            tabs.addTab(compare, "版本对照")

            compare.old_path.setText(str(old))
            compare.new_path.setText(str(new))
            compare.start_compare()
            self.assertTrue(compare.wait_for_compare())
            self.assertEqual(compare.results.topLevelItemCount(), 4)

            # One-click copy skips placeholder and copies only Items/Same (async via BackgroundTaskRunner)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                compare.copy_old_translations()
                self.assertTrue(compare.wait_for_task())
            self.assertTrue((new / "Items" / "Same" / "Schinese.dat").is_file())
            self.assertFalse((new / "Objects" / "Placeholder" / "Schinese.dat").exists())

            # Filter to translatable updates and send to WorkshopPage
            compare.filter_combo.setCurrentIndex(compare.filter_combo.findData("to_translate"))
            self.assertEqual(compare.results.topLevelItemCount(), 2)
            compare.send_to_workshop()
            self.assertIs(tabs.currentWidget(), batch)
            self.assertFalse(batch.banner_card.isHidden())
            self.assertEqual(batch.table.rowCount(), 2)
            # Tree should only include Items and NPCs, not Objects
            root_node = batch.folder_tree.topLevelItem(0)
            top_dirs = {root_node.child(i).text(0).split(" ")[0] for i in range(root_node.childCount())}
            self.assertEqual(top_dirs, {"Items", "NPCs"})

            # Jump to ManualPage from comparison (select Items/Mod)
            tabs.setCurrentWidget(compare)
            compare.search_input.setText("Mod")
            compare.results.setCurrentItem(compare.results.topLevelItem(0))
            compare.send_to_manual()
            self.assertIs(tabs.currentWidget(), manual)
            # Auto-selected changed Description row, showing old English, old Chinese, and distinct new Chinese
            self.assertEqual(manual.entries.currentRow(), 1)
            self.assertFalse(manual.review_panel.isHidden())
            self.assertEqual(manual.old_english_text.toPlainText(), "Old 12g")
            self.assertEqual(manual.old_chinese_text.toPlainText(), "旧12号")
            self.assertFalse(manual.new_chinese_ref_box.isHidden())
            self.assertEqual(manual.new_chinese_ref_text.toPlainText(), "新版12号")

            manual._use_old_chinese()
            self.assertEqual(manual.translation_text.toPlainText(), "旧12号")
            manual.translation_text.setPlainText("已修订20号")
            self.assertTrue(manual.save_current())
            self.assertEqual(
                read_dat(new / "Items" / "Mod" / "Schinese.dat").by_key()["description"].value,
                "已修订20号",
            )

            compare.close()
            batch.close()
            manual.close()

    def test_main_window_responsive_resize_and_clear_dialog(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / "pack"
            (ws / "SubA").mkdir(parents=True)
            (ws / "SubB").mkdir(parents=True)
            (ws / "SubA" / "English.dat").write_text("Name A\n", encoding="utf-8")
            (ws / "SubA" / "Schinese.dat").write_text("Name 甲\n", encoding="utf-8")
            (ws / "SubB" / "English.dat").write_text("Name B\n", encoding="utf-8")
            (ws / "SubB" / "Schinese.dat").write_text("Name 乙\n", encoding="utf-8")

            settings = QSettings(str(root / "win.ini"), QSettings.Format.IniFormat)
            win = MainWindow(settings=settings)
            self.assertEqual(win.tabs.count(), 6)
            self.assertEqual(win.tabs.tabText(3), "地图地名汉化")
            self.assertEqual(win.tabs.tabText(4), "资产浏览器")
            self.assertEqual(win.tabs.tabText(5), "设置")
            win.show()
            win.resize(780, 540)
            self.app.processEvents()
            win.resize(1360, 820)
            self.app.processEvents()

            dialog = ClearChineseDialog(win, ws, Path("SubA"))
            self.assertEqual(len(dialog.targets), 1)
            dialog.radio_all.setChecked(True)
            self.assertEqual(len(dialog.targets), 2)
            dialog.close()
            win.close()

    def test_schinese_pack_export_dialog_scopes_and_options(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / "ModPack"
            (ws / "Items" / "Gun").mkdir(parents=True)
            (ws / "Items" / "Placeholder").mkdir(parents=True)
            (ws / "Orphan").mkdir(parents=True)
            (ws / "Items" / "Gun" / "English.dat").write_text("Name Gun\n", encoding="utf-8")
            (ws / "Items" / "Gun" / "Schinese.dat").write_text("Name 步枪\n", encoding="utf-8")
            (ws / "Items" / "Placeholder" / "English.dat").write_text("Name Decal\n", encoding="utf-8")
            (ws / "Items" / "Placeholder" / "Schinese.dat").write_text("Name Decal\n", encoding="utf-8")
            (ws / "Orphan" / "Schinese.dat").write_text("Tip 提示\n", encoding="utf-8")

            settings = QSettings(str(root / "exp.ini"), QSettings.Format.IniFormat)
            batch = WorkshopPage(settings=settings)
            batch.workshop_path.setText(str(ws))
            batch.scan()
            self.assertTrue(batch.wait_for_scan())

            dialog = SchinesePackExportDialog(
                batch,
                root=ws,
                current_subfolder=Path("Items"),
                checked_entries=[],
                visible_entries=batch.visible_entries,
                all_entries=batch.all_entries,
            )
            # Default: whole folder, skip placeholder, include orphans -> Gun + Orphan (2 files)
            self.assertTrue(dialog.radio_all.isChecked())
            self.assertEqual(len(dialog.collection.items), 2)
            self.assertEqual(dialog.collection.skipped_placeholders, 1)

            # Uncheck skip placeholders -> 3 files
            dialog.skip_placeholder_check.setChecked(False)
            self.assertEqual(len(dialog.collection.items), 3)

            # Switch to subfolder Items with skip placeholders re-enabled -> only Gun (1 file)
            dialog.skip_placeholder_check.setChecked(True)
            dialog.radio_sub.setChecked(True)
            self.assertEqual(len(dialog.collection.items), 1)
            self.assertEqual(dialog.collection.items[0].relative_path.as_posix(), "Items/Gun/Schinese.dat")

            # Switch to zip mode disables folder overwrite option
            dialog.mode_zip.setChecked(True)
            self.assertEqual(dialog.selected_mode(), "zip")
            self.assertFalse(dialog.overwrite_check.isEnabled())

            dialog.close()
            batch.close()

    def test_map_locations_page_schinese_save_and_pack_export(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            map_dir = root / "SampleMap"
            (map_dir / "Bundles" / "Gun").mkdir(parents=True)
            (map_dir / "Level.dat").write_bytes(bytes([2, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0]))  # Medium 2048 (+-1024)
            hierarchy_text = (
                '"Available_Instance_ID" "5"\n"Items"\n[\n'
                '\t{\n\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\n\t\t"Instance_ID" "1"\n'
                '\t\t"Item"\n\t\t{\n\t\t\t"Position" { "X" "100" "Y" "20" "Z" "-200" }\n'
                '\t\t\t"LocationName" "Ghost Valley"\n\t\t\t"IsVisibleOnMap" "true"\n\t\t}\n\t}\n'
                '\t{\n\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\n\t\t"Instance_ID" "2"\n'
                '\t\t"Item"\n\t\t{\n\t\t\t"Position" { "X" "-2500" "Y" "20" "Z" "2500" }\n'
                '\t\t\t"LocationName" "Out_Area"\n\t\t\t"IsVisibleOnMap" "true"\n\t\t}\n\t}\n'
                ']\n'
            )
            (map_dir / "Level.hierarchy").write_text(hierarchy_text, encoding="utf-8")
            (map_dir / "Bundles" / "Gun" / "English.dat").write_text("Name Gun\n", encoding="utf-8")
            (map_dir / "Bundles" / "Gun" / "Schinese.dat").write_text("Name 枪\n", encoding="utf-8")

            settings = QSettings(str(root / "map.ini"), QSettings.Format.IniFormat)
            page = MapLocationsPage(settings=settings)
            page.map_path.setText(str(map_dir))
            page.scan()
            self.assertTrue(page.wait_for_scan())
            self.assertEqual(page.table.rowCount(), 2)
            self.assertEqual(page.table.item(0, 0).text(), "主地图区域")
            self.assertEqual(page.table.item(0, 1).text(), "Ghost_Valley")
            self.assertEqual(page.table.item(0, 2).text(), "Ghost Valley")
            self.assertEqual(page.table.item(0, 3).text(), "")
            self.assertEqual(page.table.item(1, 0).text(), "其他地名")

            # Filter to main map untranslated -> edit translation -> save to Schinese.dat
            page.category_filter.setCurrentIndex(page.category_filter.findData("untranslated_main"))
            self.assertEqual(page.table.rowCount(), 1)
            page.table.item(0, 3).setText("幽灵谷")
            with patch.object(QMessageBox, "information"):
                self.assertTrue(page.save_changes())

            # Level.hierarchy remains untouched; Schinese.dat holds Ghost_Valley -> 幽灵谷
            self.assertEqual((map_dir / "Level.hierarchy").read_text(encoding="utf-8"), hierarchy_text)
            reloaded = load_map_locations(map_dir)
            self.assertEqual(reloaded.nodes[0].name, "Ghost Valley")
            self.assertEqual(reloaded.nodes[0].translated_name, "幽灵谷")
            page.close()

            # Check SchinesePackExportDialog automatically includes map root Schinese.dat (no Level.hierarchy)
            batch = WorkshopPage(settings=settings)
            batch.workshop_path.setText(str(map_dir))
            batch.scan()
            self.assertTrue(batch.wait_for_scan())
            dialog = SchinesePackExportDialog(
                batch,
                root=map_dir,
                current_subfolder=Path("."),
                checked_entries=[],
                visible_entries=batch.visible_entries,
                all_entries=batch.all_entries,
            )
            rel_paths = [item.relative_path.as_posix() for item in dialog.collection.items]
            self.assertIn("Schinese.dat", rel_paths)
            self.assertIn("Bundles/Gun/Schinese.dat", rel_paths)
            self.assertNotIn("Level.hierarchy", dialog.preview.toPlainText())
            dialog.close()
            batch.close()

    def test_async_scan_blocks_double_click_reentrancy_and_settings_theme_persistence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / "BigMod"
            for idx in range(25):
                d = ws / f"Item_{idx:02d}"
                d.mkdir(parents=True)
                (d / "English.dat").write_text(f"Name Item {idx}\n", encoding="utf-8")

            settings = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
            win = MainWindow(settings=settings)
            batch = win.workshop_page
            batch.workshop_path.setText(str(ws))

            # Trigger scan and immediately attempt duplicate click -> must stay locked & single-run
            batch.scan()
            self.assertTrue(batch._runner.is_running)
            self.assertFalse(batch.scan_btn.isEnabled())
            batch.scan()  # ignored while running
            self.assertTrue(batch.wait_for_scan())
            self.assertTrue(batch.scan_btn.isEnabled())
            self.assertEqual(batch.table.rowCount(), 25)
            self.assertFalse(batch.progress_bar.isHidden())

            # Settings page: switch to dark mode + emerald accent + 14px font -> persists & updates active theme
            sp: SettingsPage = win.settings_page
            sp.set_theme_mode("dark")
            sp.set_accent_color("#10893e")
            sp.font_size_combo.setCurrentIndex(sp.font_size_combo.findData(14))
            self.assertEqual(get_active_theme(), ThemeConfig(mode="dark", accent="#10893e", font_size=14))
            self.assertEqual(load_theme_config(settings), ThemeConfig(mode="dark", accent="#10893e", font_size=14))

            # Reset appearance back to clean Win11 default (follow system + Win11 blue #0078d4)
            sp.reset_appearance()
            self.assertEqual(get_active_theme(), ThemeConfig(mode="auto", accent="#0078d4", font_size=13))

            # Preview settings multi-select toggles (both -> 3D only -> 2D only -> none)
            sp.preview_3d_check.setChecked(True)
            sp.preview_icons_check.setChecked(True)
            self.assertFalse(win.manual_page.right_card.isHidden())
            self.assertFalse(win.manual_page.preview_switch_bar.isHidden())

            sp.preview_icons_check.setChecked(False)
            self.assertFalse(win.manual_page.right_card.isHidden())
            self.assertTrue(win.manual_page.preview_switch_bar.isHidden())
            self.assertEqual(win.manual_page.preview_stack.currentIndex(), 0)

            sp.preview_3d_check.setChecked(False)
            sp.preview_icons_check.setChecked(True)
            self.assertFalse(win.manual_page.right_card.isHidden())
            self.assertEqual(win.manual_page.preview_stack.currentIndex(), 1)

            sp.preview_icons_check.setChecked(False)
            self.assertTrue(win.manual_page.right_card.isHidden())

            win.close()

    def test_map_radar_preview_popup_and_live_sync(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            map_dir = root / "RadarMap"
            map_dir.mkdir()
            (map_dir / "Level.dat").write_bytes(bytes([2, 0, 0, 0, 0, 0, 0, 0, 0, 3, 0]))  # Large 4096
            (map_dir / "Level.hierarchy").write_text(
                '"Available_Instance_ID" "3"\n"Items"\n[\n'
                '\t{\n\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\n\t\t"Instance_ID" "10"\n'
                '\t\t"Item"\n\t\t{\n\t\t\t"Position" { "X" "0" "Y" "20" "Z" "0" }\n'
                '\t\t\t"LocationName" "Center Town"\n\t\t\t"IsVisibleOnMap" "true"\n\t\t}\n\t}\n'
                ']\n',
                encoding="utf-8",
            )
            img = QImage(256, 256, QImage.Format.Format_ARGB32)
            img.fill(QColor("#4a7c59"))
            img.save(str(map_dir / "Chart.png"))
            img.fill(QColor("#2c4a35"))
            img.save(str(map_dir / "Map.png"))

            settings = QSettings(str(root / "radar.ini"), QSettings.Format.IniFormat)
            page = MapLocationsPage(settings=settings)
            page.map_path.setText(str(map_dir))
            page.scan()
            self.assertTrue(page.wait_for_scan())

            page.open_radar_preview()
            self.assertIsNotNone(page._preview_window)
            self.assertTrue(page._preview_window.isVisible())
            self.assertTrue(page._preview_window.gps_radio.isEnabled())
            self.assertTrue(page._preview_window.chart_radio.isEnabled())

            # Edit table cell -> radar popup updates live immediately
            page.table.item(0, 3).setText("中心城镇")
            self.assertEqual(page._preview_window.canvas._edits.get("hierarchy:10"), "中心城镇")

            # Click node signal from radar selects row in table
            page._preview_window.node_clicked.emit("hierarchy:10")
            self.assertEqual(page.table.currentRow(), 0)

            page._preview_window.close()
            page.close()

            # Verify CartographyVolume map radar projection & title on non-square offset Insane map
            adz_dir = root / "ADZRadar"
            adz_dir.mkdir()
            (adz_dir / "Level.dat").write_bytes(bytes([2, 0, 0, 0, 0, 0, 0, 0, 0, 4]))  # Insane 8192
            (adz_dir / "Level.hierarchy").write_text(
                '"Items"\n[\n'
                '\t{\n\t\t"Type" "SDG.Unturned.CartographyVolume, Assembly-CSharp"\n\t\t"Instance_ID" "448"\n'
                '\t\t"Item"\n\t\t{\n'
                '\t\t\t"Position" { "X" "-208.4522" "Y" "-325.518" "Z" "-347.2644" }\n'
                '\t\t\t"Rotation" { "X" "0" "Y" "0" "Z" "0" "W" "1" }\n'
                '\t\t\t"Scale" { "X" "2334.682" "Y" "1791.001" "Z" "2675.266" }\n'
                '\t\t}\n\t}\n'
                '\t{\n\t\t"Type" "SDG.Unturned.LocationDevkitNode, Assembly-CSharp"\n\t\t"Instance_ID" "15"\n'
                '\t\t"Item"\n\t\t{\n\t\t\t"Position" { "X" "690.2" "Y" "67.3" "Z" "-1226.1" }\n'
                '\t\t\t"LocationName" "Airfield"\n\t\t\t"IsVisibleOnMap" "true"\n\t\t}\n\t}\n'
                ']\n',
                encoding="utf-8",
            )
            chart = QImage(233, 268, QImage.Format.Format_ARGB32)
            chart.fill(QColor("#3d6148"))
            chart.save(str(adz_dir / "Chart.png"))

            adz_page = MapLocationsPage(settings=settings)
            adz_page.map_path.setText(str(adz_dir))
            adz_page.scan()
            self.assertTrue(adz_page.wait_for_scan())
            self.assertIn("测绘区 2335×2675", adz_page.summary.text())
            adz_page.open_radar_preview()
            self.assertIn("测绘区 2335×2675", adz_page._preview_window.windowTitle())
            u, v = adz_page._preview_window.canvas._world_to_uv(690.2, -1226.1, 67.3)
            self.assertAlmostEqual(u, 0.8849, places=3)
            self.assertAlmostEqual(v, 0.8285, places=3)
            adz_page._preview_window.close()
            adz_page.close()

    def test_asset_browser_gallery_side_drawer_detail_sheet_and_jump_to_manual(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            mod = root / "MyMod" / "Bundles"
            (mod / "Items" / "Supplies" / "Ingot").mkdir(parents=True)
            (mod / "Items" / "Guns" / "Blaster").mkdir(parents=True)
            (mod / "Items" / "Supplies" / "Ingot" / "Ingot.dat").write_text(
                "Type Supply\nRarity Common\nID 7001\n", encoding="utf-8"
            )
            (mod / "Items" / "Supplies" / "Ingot" / "English.dat").write_text("Name Steel Ingot\n", encoding="utf-8")
            (mod / "Items" / "Supplies" / "Ingot" / "Schinese.dat").write_text("Name 钢锭\n", encoding="utf-8")

            (mod / "Items" / "Guns" / "Blaster" / "Blaster.dat").write_text(
                "Type Gun\nRarity Rare\nID 7002\nRange 180\nPlayer_Damage 45\n"
                "Blueprints 1\nBlueprint_0_Type Tool\nBlueprint_0_Supplies 1\n"
                "Blueprint_0_Supply_0_ID 7001\nBlueprint_0_Supply_0_Amount 4\n",
                encoding="utf-8",
            )
            (mod / "Items" / "Guns" / "Blaster" / "English.dat").write_text(
                "Name Blaster\nDescription <color=rare>Laser</color> gun.\n", encoding="utf-8"
            )
            (mod / "Items" / "Guns" / "Blaster" / "Schinese.dat").write_text(
                "Name 爆能枪\nDescription <color=rare>激光</color>步枪。\n", encoding="utf-8"
            )

            settings = QSettings(str(root / "ab.ini"), QSettings.Format.IniFormat)
            settings.setValue("prefs/browser_merge_vanilla", False)
            settings.setValue("paths/auto_detected_once", True)

            win = MainWindow(settings=settings)
            ab = win.asset_browser_page
            win.tabs.setCurrentWidget(ab)
            win.show()
            self.app.processEvents()
            ab.root_input.setText(str(mod))
            ab.scan()
            self.assertTrue(ab.wait_for_scan())
            self.assertEqual(ab.model.rowCount(), 2)

            # Filter drawer: filter to only items with blueprints -> only Blaster #7002
            ab.open_filter_drawer()
            self.assertTrue(ab.filter_drawer.isVisible())
            ab.filter_drawer.only_bp_check.setChecked(True)
            self.assertEqual(ab.model.rowCount(), 1)
            self.assertEqual(ab.model.record_at(0).asset_id, 7002)

            # Toggling preview in side drawer syncs back to SettingsPage
            ab.filter_drawer.preview_3d_check.setChecked(False)
            self.assertFalse(win.settings_page.preview_3d_check.isChecked())
            ab.filter_drawer.slide_close()

            # Click item -> slide up detail sheet, navigate to material #7001, then go back, then jump to ManualPage
            ab._on_item_clicked(ab.model.index(0, 0))
            self.assertTrue(ab.detail_sheet.isVisible())
            self.assertEqual(ab.detail_sheet.title_label.text(), "爆能枪")

            ab.detail_sheet._jump_to_item_ref(7001)
            self.assertEqual(ab.detail_sheet.title_label.text(), "钢锭")
            self.assertTrue(ab.detail_sheet.back_btn.isEnabled())
            ab.detail_sheet._go_back()
            self.assertEqual(ab.detail_sheet.title_label.text(), "爆能枪")

            ab.detail_sheet._open_in_manual()
            self.assertIs(win.tabs.currentWidget(), win.manual_page)
            self.assertEqual(win.manual_page._active_source, mod / "Items" / "Guns" / "Blaster" / "English.dat")

            # Edit description in ManualPage and save -> AssetBrowser & DetailSheet stay 100% synced in real time!
            win.manual_page.entries.setCurrentCell(1, 0)
            win.manual_page.translation_text.setPlainText("<color=rare>升级版激光</color>步枪。")
            self.assertTrue(win.manual_page.save_current())
            self.assertEqual(ab.model.record_at(0).chinese_desc, "<color=rare>升级版激光</color>步枪。")
            ab._on_item_clicked(ab.model.index(0, 0))
            self.assertIn("升级版激光", ab.detail_sheet.desc_label.text())
            ab.detail_sheet.raw_zh_radio.setChecked(True)
            self.assertIn("升级版激光", ab.detail_sheet.raw_text.toPlainText())
            ab.detail_sheet.slide_close()

            # Multi-root selection shows chip bar & scans multiple mods together
            mod2 = root / "SecondMod" / "Bundles"
            (mod2 / "Items" / "Supplies" / "Core").mkdir(parents=True)
            (mod2 / "Items" / "Supplies" / "Core" / "Core.dat").write_text("Type Supply\nID 8801\n", encoding="utf-8")
            (mod2 / "Items" / "Supplies" / "Core" / "English.dat").write_text("Name Power Core\n", encoding="utf-8")
            ab.set_selected_roots([root / "MyMod", root / "SecondMod"])
            self.assertFalse(ab.sources_chip_bar.isHidden())
            ab.filter_drawer.only_bp_check.setChecked(False)
            ab.scan()
            self.assertTrue(ab.wait_for_scan())
            self.assertEqual(ab.model.rowCount(), 3)

            win.close()

    def test_update_checker_startup_popup_and_settings_dialog(self):
        from unturned_translator.core.updater import UpdateInfo
        from unturned_translator.update_ui import UpdateDetailDialog

        fake_update = UpdateInfo(
            current_version="1.6.0",
            latest_version="9.9.9",
            tag_name="v9.9.9",
            release_name="未转变者汉化 v9.9.9",
            published_at="2026-12-22",
            release_notes="### 新增功能\n- 测试更新说明",
            html_url="https://github.com/satanichia520-2026/unturned-zh-tool/releases/tag/v9.9.9",
            download_url="https://github.com/satanichia520-2026/unturned-zh-tool/releases/download/v9.9.9/unturned-zh-tool-v9.9.9.exe",
            has_update=True,
        )

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = QSettings(str(root / "upd.ini"), QSettings.Format.IniFormat)
            settings.setValue("paths/auto_detected_once", True)

            win = MainWindow(settings=settings)
            win.show()
            self.app.processEvents()

            # Startup silent check -> shows bottom-right UpdateNoticePopup
            with patch("unturned_translator.app.check_latest_release", return_value=fake_update):
                win.check_updates_on_startup()
                self.assertTrue(win._startup_update_runner.wait_until_idle(5000))
            self.assertTrue(win.update_popup.isVisible())
            self.assertIn("v9.9.9", win.update_popup.title_label.text())

            # Ignore version hides popup & prevents repeat startup popup
            win.update_popup._on_ignore()
            self.assertFalse(win.update_popup.isVisible())
            self.assertEqual(settings.value("updates/ignored_version"), "9.9.9")

            # Manual check in Settings opens UpdateDetailDialog with release notes & download button
            shown_dialogs: list[str] = []

            def _fake_exec(dlg: UpdateDetailDialog) -> int:
                shown_dialogs.append(dlg.windowTitle() + "|" + dlg.notes_browser.toPlainText())
                return 0

            with (
                patch("unturned_translator.settings_page.check_latest_release", return_value=fake_update),
                patch.object(UpdateDetailDialog, "exec", _fake_exec),
            ):
                win.settings_page.check_for_updates()
                self.assertTrue(win.settings_page.wait_for_update_check(5000))
            self.assertEqual(len(shown_dialogs), 1)
            self.assertIn("v9.9.9", shown_dialogs[0])
            self.assertIn("测试更新说明", shown_dialogs[0])

            win.close()

    def test_customizable_shortcuts_settings_dispatch_and_persistence(self):
        from unturned_translator.shortcuts import find_conflict, load_shortcuts

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = QSettings(str(root / "sc.ini"), QSettings.Format.IniFormat)
            settings.setValue("paths/auto_detected_once", True)

            win = MainWindow(settings=settings)
            sp = win.settings_page

            # Defaults loaded and reflected on button labels
            self.assertEqual(sp.shortcuts()["global.save"], "Ctrl+S")
            self.assertIn("Ctrl+S", win.manual_page.save_button.text())
            self.assertIn("Ctrl+S", win.map_locations_page.save_btn.text())

            # Rebind global.save -> Ctrl+Alt+S updates live labels & persists to QSettings
            self.assertTrue(sp.set_shortcut("global.save", "Ctrl+Alt+S"))
            self.assertIn("Ctrl+Alt+S", win.manual_page.save_button.text())
            self.assertIn("Ctrl+Alt+S", win.map_locations_page.save_btn.text())
            self.assertEqual(load_shortcuts(settings)["global.save"], "Ctrl+Alt+S")

            # Conflict detection: overlapping scope conflicts, disjoint page scopes allowed
            self.assertIsNotNone(find_conflict(sp.shortcuts(), "manual.save_next", "Ctrl+Alt+S"))
            self.assertTrue(sp.set_shortcut("map.open_radar", "Ctrl+E"))
            self.assertIsNone(find_conflict(sp.shortcuts(), "browser.toggle_filter", "Ctrl+E"))
            self.assertTrue(sp.set_shortcut("browser.toggle_filter", "Ctrl+E"))

            # Dispatching global tab switch & browser filter toggle works
            self.assertTrue(win._execute_shortcut_action("global.tab_5"))
            self.assertIs(win.tabs.currentWidget(), win.asset_browser_page)
            self.assertTrue(win._execute_shortcut_action("browser.toggle_filter"))
            self.assertTrue(win.asset_browser_page.filter_drawer.is_open)

            # Reset all defaults restores Ctrl+S
            sp.reset_shortcuts()
            self.assertEqual(sp.shortcuts()["global.save"], "Ctrl+S")
            self.assertIn("Ctrl+S", win.manual_page.save_button.text())

            win.close()

    def test_dark_mode_legacy_widgets_cleaned_and_alternating_rows_disabled(self):
        from qfluentwidgets import CheckBox, RadioButton, TogglePushButton
        from unturned_translator.map_preview_window import MapPreviewWindow

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = QSettings(str(root / "dark.ini"), QSettings.Format.IniFormat)
            settings.setValue("theme/mode", "dark")
            settings.setValue("paths/auto_detected_once", True)

            win = MainWindow(settings=settings)
            self.assertFalse(win.workshop_page.folder_tree.alternatingRowColors())
            self.assertFalse(win.workshop_page.table.alternatingRowColors())
            self.assertFalse(win.manual_page.entries.alternatingRowColors())
            self.assertFalse(win.comparison_page.results.alternatingRowColors())
            self.assertFalse(win.comparison_page.keys.alternatingRowColors())
            self.assertFalse(win.map_locations_page.table.alternatingRowColors())
            self.assertFalse(win.asset_browser_page.category_tree.alternatingRowColors())
            self.assertFalse(win.asset_browser_page.table_view.alternatingRowColors())
            self.assertIsInstance(win.manual_page.path_toggle, TogglePushButton)
            self.assertIsInstance(win.manual_page.model_viewer.auto_rotate_check, CheckBox)

            radar = MapPreviewWindow(win)
            self.assertEqual(radar.objectName(), "popupWindow")
            self.assertIsInstance(radar.gps_radio, RadioButton)
            self.assertIsInstance(radar.show_labels_check, CheckBox)
            radar.close()
            win.close()

    def test_export_and_import_dialogs_support_grouped_json_and_excel(self):
        import json
        from unturned_translator.core.json_io import export_entries_to_json
        from unturned_translator.core.workshop import scan_workshop_entries
        from unturned_translator.workshop_dialogs import ExcelExportDialog, ExcelImportPreviewDialog

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / "mod"
            (ws / "Items" / "Sword").mkdir(parents=True)
            (ws / "Items" / "Sword" / "English.dat").write_text("Name Iron Sword\nDescription Sharp.\n", encoding="utf-8")

            exp_dlg = ExcelExportDialog(None, checked_count=1, visible_count=1, has_review_context=True, default_format="json")
            self.assertEqual(exp_dlg.selected_format(), "json")
            self.assertTrue(exp_dlg.col_box.isHidden())
            self.assertFalse(exp_dlg.json_box.isHidden())
            self.assertTrue(exp_dlg.include_json_rules())
            exp_dlg.fmt_excel.setChecked(True)
            self.assertEqual(exp_dlg.selected_format(), "xlsx")
            self.assertFalse(exp_dlg.col_box.isHidden())
            self.assertTrue(exp_dlg.json_box.isHidden())
            exp_dlg.close()

            entries = scan_workshop_entries(ws)
            jres = export_entries_to_json(entries, root / "mod_zh.json")
            data = json.loads(jres.primary_path.read_text(encoding="utf-8"))
            data["files"][0]["entries"]["Name"]["zh"] = "铁剑"
            jres.primary_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

            imp_dlg = ExcelImportPreviewDialog(None, ws, [jres.primary_path])
            self.assertIsNotNone(imp_dlg.plan)
            self.assertEqual(len(imp_dlg.plan.file_plans), 1)
            self.assertTrue(imp_dlg.ok_button.isEnabled())
            self.assertTrue(imp_dlg.export_err_log_btn.isHidden())
            imp_dlg.close()

            # Error dialog keeps <br> literal, supports privacy toggle, and import preview reveals log export on error
            from unturned_translator.error_dialog import ErrorDetailDialog

            err_dlg = ErrorDetailDialog(
                None,
                title="无法保存 Schinese.dat",
                summary="占位符或格式标记不一致（允许自由使用 <br>）：Interactability_Text_Line_1",
                context={"文件": r"C:\Users\Alice\Mod\English.dat"},
                tb_text="ValueError: token mismatch",
            )
            self.assertIn("<br>", err_dlg.detail_edit.toPlainText())
            self.assertNotIn("Alice", err_dlg.detail_edit.toPlainText())
            err_dlg.sanitize_check.setChecked(False)
            self.assertIn("Alice", err_dlg.detail_edit.toPlainText())
            err_dlg.close()

            bad_json = root / "bad.json"
            bad_json.write_text("{ broken json", encoding="utf-8")
            bad_imp = ExcelImportPreviewDialog(None, ws, [bad_json])
            self.assertIsNone(bad_imp.plan)
            self.assertFalse(bad_imp.ok_button.isEnabled())
            self.assertFalse(bad_imp.export_err_log_btn.isHidden())
            bad_imp.close()

    def test_ui_ux_p0_p1_fixes_dark_canvas_danger_btn_font_size_esc_and_lossless_theme(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QApplication
        from unturned_translator.app import MainWindow
        from unturned_translator.map_preview_window import MapPreviewWindow
        from unturned_translator.ui_style import ThemeConfig, apply_theme, contrast_ratio, get_active_palette

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            qs = QSettings(str(root / "ux_test.ini"), QSettings.Format.IniFormat)
            win = MainWindow(settings=qs)
            win.resize(1120, 760)
            win.show()
            QApplication.processEvents()

            # P0 #3: Font size propagates to Fluent controls (PushButton / LineEdit / ComboBox)
            apply_theme(ThemeConfig(mode="dark", accent="#0078d4", font_size=12))
            win._on_theme_changed()
            QApplication.processEvents()
            self.assertEqual(win.workshop_page.clear_zh_btn.font().pixelSize(), 12)
            self.assertEqual(win.workshop_page.workshop_path.font().pixelSize(), 12)
            self.assertEqual(win.workshop_page.status_filter.font().pixelSize(), 12)

            # P0 #1: AssetBrowserPage grid_view canvas is dark (NOT pure white #ffffff) in Dark Mode
            ab = win.asset_browser_page
            win.tabs.setCurrentWidget(ab)
            ab.view_stack.setCurrentIndex(0)
            QApplication.processEvents()
            grid_img = ab.grid_view.viewport().grab().toImage()
            sample_px = grid_img.pixelColor(min(10, grid_img.width() - 1), min(10, grid_img.height() - 1))
            self.assertLess(sample_px.red(), 80, f"Dark grid_view leaked bright pixel {sample_px.name()}")

            # P0 #2: Danger button renders distinct red in Dark Mode and Light Mode
            win.tabs.setCurrentWidget(win.workshop_page)
            QApplication.processEvents()
            dark_danger = win.workshop_page.clear_zh_btn.grab().toImage().pixelColor(8, 16)
            dark_neutral = win.workshop_page.export_pack_btn.grab().toImage().pixelColor(8, 16)
            self.assertNotEqual(dark_danger.name(), dark_neutral.name())
            self.assertGreater(dark_danger.red(), dark_danger.blue())

            # P1: High-contrast Dark Mode link & accent_text tokens (>= 4.6:1)
            pal = get_active_palette()
            self.assertGreaterEqual(contrast_ratio(pal.link_color, pal.card_bg), 4.6)
            self.assertGreaterEqual(contrast_ratio(pal.accent_text, pal.card_bg), 4.6)
            self.assertIn(pal.link_color, win.settings_page.repo_link_label.text())

            # P0 #4: SegmentedProgressBar tooltip populated and does not crash at 14px bold
            win.workshop_page.progress_bar.set_counts(translated=100, partial=0, placeholder=0, needs_check=0, total=100)
            self.assertIn("已翻译 100", win.workshop_page.progress_bar.toolTip())

            # P1: ManualPage translation_text disabled before loading any file
            self.assertFalse(win.manual_page.translation_text.isEnabled())

            # P1: AssetBrowserPage unified Esc closes filter_drawer first, then detail_sheet
            win.tabs.setCurrentWidget(ab)
            ab.detail_sheet._is_open = True
            ab.detail_sheet._closing = False
            ab.detail_sheet.show()
            ab.filter_drawer._is_open = True
            ab.filter_drawer._closing = False
            ab.filter_drawer.show()
            ab._dismiss_top_overlay()
            self.assertTrue(ab.filter_drawer._closing or not ab.filter_drawer._is_open)
            self.assertTrue(ab.detail_sheet._is_open and not ab.detail_sheet._closing)
            ab.filter_drawer._is_open = False
            ab.filter_drawer._closing = False
            ab._dismiss_top_overlay()
            self.assertTrue(ab.detail_sheet._closing or not ab.detail_sheet._is_open)

            # P1: Responsive minimum widths fit cleanly inside window bounds
            self.assertLessEqual(ab.minimumSizeHint().width(), 772)
            radar = MapPreviewWindow(win)
            self.assertLessEqual(radar.minimumSizeHint().width(), 620)
            radar.close()
            self.assertGreaterEqual(win.update_popup.minimumWidth(), 360)

            # Restore default light mode for clean teardown
            apply_theme(ThemeConfig(mode="light", accent="#0078d4", font_size=13))
            win.close()

    def test_async_workshop_batch_operations_and_main_window_signal_coordination(self):
        import json
        from PySide6.QtWidgets import QDialog, QFileDialog

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / "AsyncMod"
            (ws / "Items" / "Blade").mkdir(parents=True)
            (ws / "Items" / "Blade" / "English.dat").write_text("Name Blade\nDescription Sharp.\n", encoding="utf-8")

            settings = QSettings(str(root / "async_ws.ini"), QSettings.Format.IniFormat)
            settings.setValue("paths/auto_detected_once", True)
            win = MainWindow(settings=settings)
            batch = win.workshop_page
            batch.workshop_path.setText(str(ws))
            batch.scan()
            self.assertTrue(batch.wait_for_scan())
            self.assertEqual(batch.table.rowCount(), 1)

            # MainWindow signal seam routes WorkshopPage -> ManualPage cleanly
            batch.table.selectRow(0)
            batch.open_in_manual()
            self.assertIs(win.tabs.currentWidget(), win.manual_page)

            # Async JSON export via WorkshopPage._runner
            out_json = root / "exported_zh.json"
            with (
                patch("unturned_translator.workshop_page.ExcelExportDialog.exec", return_value=QDialog.DialogCode.Accepted),
                patch("unturned_translator.workshop_page.ExcelExportDialog.selected_format", return_value="json"),
                patch.object(QFileDialog, "getSaveFileName", return_value=(str(out_json), "JSON")),
                patch.object(QMessageBox, "information"),
            ):
                batch.export_excel()
                self.assertTrue(batch.wait_for_task())
            self.assertTrue(out_json.is_file())

            # Translate JSON & run async import -> writes Schinese.dat and refreshes table to 已翻译
            payload = json.loads(out_json.read_text(encoding="utf-8"))
            payload["files"][0]["entries"]["Name"]["zh"] = "长刃"
            payload["files"][0]["entries"]["Description"]["zh"] = "锋利。"
            out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

            with (
                patch.object(QFileDialog, "getOpenFileNames", return_value=([str(out_json)], "JSON")),
                patch("unturned_translator.workshop_page.ExcelImportPreviewDialog.exec", return_value=QDialog.DialogCode.Accepted),
                patch.object(QMessageBox, "information"),
            ):
                batch.import_excel()
                self.assertTrue(batch.wait_for_task())
            self.assertEqual(batch.table.item(0, 2).text(), "已翻译")
            self.assertEqual(read_dat(ws / "Items" / "Blade" / "Schinese.dat").by_key()["name"].value, "长刃")

            # Async batch clear -> deletes Schinese.dat and refreshes table back to 未翻译
            with (
                patch("unturned_translator.workshop_page.ClearChineseDialog.exec", return_value=QDialog.DialogCode.Accepted),
                patch.object(QMessageBox, "information"),
            ):
                batch.clear_chinese_files()
                self.assertTrue(batch.wait_for_task())
            self.assertFalse((ws / "Items" / "Blade" / "Schinese.dat").exists())
            self.assertEqual(batch.table.item(0, 2).text(), "未翻译（无中文文件）")

            win.close()


if __name__ == "__main__":
    unittest.main()
