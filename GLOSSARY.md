# Unturned Localization Workbench

The domain of `unturned-zh-tool` — translating, proofreading, packaging, and inspecting Unturned vanilla, curated map, and Steam Workshop mod localization assets.

## Localization & Transfer

**Dat Document**:
A single Unturned key-value localization file (`English.dat` or `Schinese.dat`) preserving original comments, blank lines, and line endings.
_Avoid_: Config file, text file, INI

**Localization Entry**:
One translatable pair of an `English.dat` source file and its sibling `Schinese.dat` target file under a **Mod Root**, together with its translation progress and status.
_Avoid_: Item row, file entry, task item

**Mod Root**:
A directory containing Unturned `Bundles/` or map files (such as a Steam Workshop mod folder, a curated map folder, or the vanilla game `Bundles/`).
_Avoid_: Base dir, parent folder, workspace

**Transfer Package**:
An external exchange artifact (`.xlsx` workbook or grouped `.json` file set) exported from a set of **Localization Entries** for human or AI translation and imported back into `Schinese.dat` files.
_Avoid_: Export sheet, dump file

**Transfer Plan**:
A dry-run validation and merge summary produced before applying a **Transfer Package** to disk, listing pending file writes, unchanged entries, skipped rows, and validation errors.
_Avoid_: Import preview, diff result

**Schinese Pack**:
A minimal release folder containing only `Schinese.dat` files copied under their original relative directory structure from a **Mod Root**.
_Avoid_: Patch folder, overlay export

## Map Locations

**Map Location**:
A named place node read exclusively from a map's `Level.hierarchy` or legacy `Environment/Nodes.dat` and localized non-invasively via its normalized key (`space -> _`) in the map root's `Schinese.dat`.
_Avoid_: Waypoint, map node file

## Assets & Media

**Asset Record**:
A parsed Unturned game asset (item, vehicle, object, natural resource, NPC, quest, or dialogue) with its ID, GUID, rarity, localized names/descriptions, and crafting **Blueprints**.
_Avoid_: Item object, metadata row

**Blueprint**:
A crafting, repair, salvage, or refill rule declared by an **Asset Record**, linking input materials, non-consumed tools, and output products.
_Avoid_: Recipe dict

**Asset Media**:
The visual representation of an **Asset Record** — either an interactive 3D Unity prefab preview (with default weapon attachments assembled) or an offscreen-rendered transparent 2D PNG icon stored flat by GUID.
_Avoid_: Thumbnail cache, preview image

## Preferences & Versioning

**App Preferences**:
The unified persisted user settings covering theme, accent, font size, Steam and icon directories, preview toggles, asset browser options, update reminders, and keyboard shortcuts.
_Avoid_: QSettings bag, UI config

**Version Diff**:
A file-level and key-level comparison between an old and new **Mod Root** identifying unchanged, modified, added, or deleted `English.dat` entries and safe carry-forward candidates.
_Avoid_: Migration diff, folder compare
