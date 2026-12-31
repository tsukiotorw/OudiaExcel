from pathlib import Path
import secrets
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from src.ui.timetable_image_exporter import TimetableImageExporter
from src.ui.timetable_preview import TimetablePreview

from src.application.oud2_loader import load_oud2
from src.application.station_timetable import generate_station_timetable
from src.application.station_alias_settings import (
    load_station_aliases,
    load_display_config,
    save_station_settings,
    load_station_no_mark,
    migrate_legacy_settings,
    find_moved_settings,
    inherit_settings,
    get_settings_dir,
    change_settings_dir,
)
from src.application.excel_export import export_station_timetable
from src.application.preset_settings import (
    Preset,
    load_official_presets,
    load_presets,
    load_presets_file,
    merge_presets,
    overwrite_preset,
    rename_preset,
    delete_preset,
    save_presets,
    apply_preset,
)

from src.models.railway import Railway
from src.models.station import Station
from src.models.timetable import StationTimetable

from src.timetable.display_config import TimetableDisplayConfig


class MainWindow:
    """OuDiaExcelのメインウィンドウ。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("OuDiaExcel")
        self.root.geometry("1200x750")

        self.file_path = tk.StringVar()
        self.railway: Railway | None = None
        self.selected_station: Station | None = None
        self.selected_station_text = tk.StringVar(value="未選択")

        self.station_timetable: StationTimetable | None = None
        self.display_config = TimetableDisplayConfig()

        self._create_widgets()


    def _create_widgets(self) -> None:
        """画面のウィジェットを作成する。"""
        frame = tk.Frame(self.root, padx=20, pady=20)
        frame.pack(fill=tk.BOTH, expand=True)

        label = tk.Label(
            frame,
            text="OuDiaSecondファイル",
        )
        label.pack(anchor=tk.W)

        file_frame = tk.Frame(frame)
        file_frame.pack(fill=tk.X, pady=(8, 0))

        entry = tk.Entry(
            file_frame,
            textvariable=self.file_path,
        )
        entry.pack(
            side=tk.LEFT,
            fill=tk.X,
            expand=True,
        )

        open_button = tk.Button(
            file_frame,
            text="ファイルを開く",
            command=self._open_file,
        )
        open_button.pack(
            side=tk.LEFT,
            padx=(8, 0),
        )

        station_label = tk.Label(
            frame,
            text="駅",
        )
        station_label.pack(anchor=tk.W)

        self.station_combo = ttk.Combobox(
            frame,
            textvariable=self.selected_station_text,
            state="readonly",
        )
        self.station_combo.pack(
            fill=tk.X,
            pady=(8, 0),
        )

        self.station_combo.bind(
            "<<ComboboxSelected>>",
            self._on_station_selected,
        )

        selected_frame = tk.Frame(frame)
        selected_frame.pack(
            fill=tk.X,
            pady=(10, 0),
        )

        selected_label = tk.Label(
            selected_frame,
            text="選択駅:",
        )
        selected_label.pack(side=tk.LEFT)

        selected_value = tk.Label(
            selected_frame,
            textvariable=self.selected_station_text,
        )
        selected_value.pack(side=tk.LEFT, padx=(8, 0))

        button_frame = tk.Frame(frame)
        button_frame.pack(
            anchor=tk.E,
            pady=(10, 0),
        )

        alias_button = tk.Button(
            button_frame,
            text="駅略称設定",
            command=self._open_station_alias_editor,
        )
        alias_button.pack(side=tk.LEFT, padx=(0, 8))

        preset_button = tk.Button(
            button_frame,
            text="プリセット",
            command=self._open_preset_dialog,
        )
        preset_button.pack(side=tk.LEFT, padx=(0, 8))

        export_button = tk.Button(
            button_frame,
            text="Excel出力",
            command=self._export_excel,
        )
        export_button.pack(side=tk.LEFT, padx=(0, 8))

        png_export_button = tk.Button(
            button_frame,
            text="PNG出力",
            command=self._export_png,
        )
        png_export_button.pack(side=tk.LEFT)

        settings_dir_button = tk.Button(
            button_frame,
            text="保存先",
            command=self._open_settings_dir_dialog,
        )
        settings_dir_button.pack(side=tk.LEFT, padx=(8, 0))

        self.timetable_preview = TimetablePreview(
            frame,
            display_config=self.display_config,
            on_display_config_changed=self._save_display_config,
        )
        self.timetable_preview.pack(
            fill=tk.BOTH,
            expand=True,
            pady=(15, 0),
        )


    def _open_file(self) -> None:
        """OuDiaSecondファイルを選択して読み込む。"""
        selected_file = filedialog.askopenfilename(
            title="OuDiaSecondファイルを選択",
            filetypes=[
                ("OuDiaSecond files", "*.oud2"),
                ("All files", "*.*"),
            ],
        )

        if not selected_file:
            return

        self.file_path.set(str(Path(selected_file)))

        # OuDiaSecondファイルを読み込む
        try:
            self.railway = load_oud2(Path(selected_file))
        except Exception as exc:
            self._show_message(
                "読み込みエラー",
                f"ファイルの読み込みに失敗しました。\n\n{exc}",
            )
            return

        self._restore_settings(Path(selected_file))

    def _restore_settings(self, selected_file: Path) -> None:
        """路線の保存済み設定を読み込み、画面に反映する。"""
        # 駅略称設定を復元する
        self._prepare_settings(selected_file)

        try:
            aliases = load_station_aliases(Path(selected_file))
        except ValueError as exc:
            self._show_message(
                "駅略称設定エラー",
                f"駅略称設定を読み込めませんでした。\n\n{exc}",
            )
            aliases = {}

        for station in self.railway.stations:
            station.short_name = aliases.get(station.name, "")

        # 無印設定を復元する
        try:
            station_no_mark = load_station_no_mark(
                Path(selected_file)
            )
        except (OSError, ValueError) as exc:
            self._show_message(
                "無印設定エラー",
                f"無印設定を読み込めませんでした。\n\n{exc}",
            )
            station_no_mark = {}

        for station in self.railway.stations:
            station.is_no_mark = station_no_mark.get(
                station.name,
                False,
            )

        # 表示設定を復元する
        try:
            self.display_config = load_display_config(
                Path(selected_file)
            )
        except (OSError, ValueError) as exc:
            self._show_message(
                "表示設定エラー",
                f"表示設定を読み込めませんでした。\n\n{exc}",
            )
            self.display_config = TimetableDisplayConfig()

        # プレビューにも復元した設定を反映する
        self.timetable_preview.display_config = self.display_config

        self.selected_station = None
        self.station_timetable = None
        self.selected_station_text.set("未選択")

        self._update_station_list()

        if self.railway.stations:
            self.station_combo.current(0)
            self._on_station_selected()


    def _open_settings_dir_dialog(self) -> None:
        """設定の保存先を表示し、変更できるようにする。"""
        dialog = tk.Toplevel(self.root)
        dialog.title("設定の保存先")
        dialog.transient(self.root)
        dialog.resizable(False, False)

        container = ttk.Frame(dialog, padding=12)
        container.pack(fill=tk.BOTH, expand=True)

        current = tk.StringVar()

        try:
            current.set(str(get_settings_dir()))
        except ValueError as exc:
            current.set(str(exc))

        ttk.Label(container, text="現在の保存先").pack(anchor=tk.W)
        ttk.Label(
            container,
            textvariable=current,
            wraplength=420,
        ).pack(anchor=tk.W, pady=(4, 8))
        ttk.Label(
            container,
            text="変更すると設定ファイルをコピーします。元のファイルは残ります。",
        ).pack(anchor=tk.W)

        def change() -> None:
            directory = filedialog.askdirectory(
                parent=dialog,
                title="保存先のフォルダを選択",
            )

            if not directory:
                return

            try:
                change_settings_dir(Path(directory))
                current.set(str(get_settings_dir()))
            except ValueError as exc:
                self._show_message(
                    "保存先の変更エラー",
                    f"保存先を変更できませんでした。\n\n{exc}",
                )
                return

            # 変更先の設定が優先されるため、読み込み直す。
            if self.railway is not None:
                self._restore_settings(Path(self.file_path.get()))

        button_frame = ttk.Frame(container)
        button_frame.pack(fill=tk.X, pady=(12, 0))
        ttk.Button(
            button_frame,
            text="保存先を変更",
            command=change,
        ).pack(side=tk.LEFT)
        ttk.Button(
            button_frame,
            text="閉じる",
            command=dialog.destroy,
        ).pack(side=tk.RIGHT)

        dialog.grab_set()

    def _prepare_settings(self, oud2_path: Path) -> None:
        """旧形式の移行と、移動した路線の設定の引き継ぎを行う。"""
        try:
            migrate_legacy_settings(oud2_path)
            moved = find_moved_settings(oud2_path)

            if moved is not None and messagebox.askyesno(
                "設定の引き継ぎ",
                "同じ名前の路線の設定があります（移動前のファイルは"
                "見つかりません）。引き継ぎますか？",
                parent=self.root,
            ):
                inherit_settings(oud2_path, moved)

        except (OSError, ValueError) as exc:
            self._show_message(
                "設定エラー",
                f"設定を準備できませんでした。\n\n{exc}",
            )

    def _update_station_list(self) -> None:
        """駅一覧を更新する。"""
        if self.railway is None:
            self.station_combo["values"] = ()
            return

        self.station_combo["values"] = [
            station.name
            for station in self.railway.stations
        ]


    def _on_station_selected(
        self,
        _event: tk.Event | None = None,
    ) -> None:
        """駅が選択されたときに時刻表を生成する。"""
        if self.railway is None:
            return

        station_index = self.station_combo.current()

        if not 0 <= station_index < len(self.railway.stations):
            return

        self.selected_station = self.railway.stations[station_index]
        self.selected_station_text.set(
            self.selected_station.name
        )

        self._generate_timetable()


    def _generate_timetable(self) -> None:
        """選択された駅の駅時刻表を生成する。"""
        if self.railway is None:
            self._show_message(
                "未読み込み",
                "OuDiaSecondファイルを読み込んでください。",
            )
            return

        if self.selected_station is None:
            self._show_message(
                "駅未選択",
                "駅を選択してください。",
            )
            return

        try:
            self.station_timetable = generate_station_timetable(
                self.railway,
                self.selected_station,
            )
        except Exception as exc:
            self._show_message(
                "時刻表生成エラー",
                f"時刻表の生成に失敗しました。\n\n{exc}"
            )
            return

        self.timetable_preview.set_timetable(
            self.station_timetable,
        )


    def _export_excel(self) -> None:
        """生成済みの駅時刻表をExcelファイルへ出力する。"""
        if self.station_timetable is None:
            self._show_message(
                "時刻表未生成",
                "先に時刻表を生成してください。",
            )
            return

        output_path = filedialog.asksaveasfilename(
            title="Excelファイルを保存",
            defaultextension=".xlsx",
            filetypes=[
                ("Excelファイル", "*.xlsx"),
                ("すべてのファイル", "*.*"),
            ],
        )

        if not output_path:
            return

        try:
            export_station_timetable(
                self.station_timetable,
                Path(output_path),
                self.display_config,
            )
        except Exception as exc:
            self._show_message(
                "Excel出力エラー",
                f"Excelファイルの出力に失敗しました。\n\n{exc}",
            )
            return

        self._show_message(
            "Excel出力完了",
            f"Excelファイルを出力しました。\n\n{output_path}",
        )

    def _export_png(self) -> None:
        """プレビューの時刻表をPNG画像として出力する。"""
        if self.station_timetable is None:
            self._show_message(
                "時刻表未生成",
                "先に時刻表を生成してください。",
            )
            return

        output_path = filedialog.asksaveasfilename(
            title="PNG画像を保存",
            defaultextension=".png",
            filetypes=[
                ("PNG画像", "*.png"),
                ("すべてのファイル", "*.*"),
            ],
        )

        if not output_path:
            return

        try:
            TimetableImageExporter.export(
                self.timetable_preview.canvas,
                Path(output_path),
            )
        except Exception as exc:
            self._show_message(
                "PNG出力エラー",
                f"PNG画像の出力に失敗しました。\n\n{exc}",
            )
            return

        self._show_message(
            "PNG出力完了",
            f"PNG画像を出力しました。\n\n{output_path}",
        )

    def _open_preset_dialog(self) -> None:
        """プリセット選択ウィンドウを開く。"""
        if self.railway is None:
            self._show_message(
                "未読み込み",
                "先にOuDiaSecondファイルを読み込んでください。",
            )
            return

        try:
            official_presets = load_official_presets()
            user_presets = load_presets(
                Path(self.file_path.get())
            )
        except (OSError, ValueError) as exc:
            self._show_message(
                "プリセット読み込みエラー",
                f"プリセットを読み込めませんでした。\n\n{exc}",
            )
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("プリセット")
        dialog.transient(self.root)
        dialog.resizable(False, False)

        container = ttk.Frame(dialog, padding=12)
        container.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            container,
            text="適用するプリセットを選択してください。",
        ).pack(anchor=tk.W, pady=(0, 8))

        preset_list = tk.Listbox(
            container,
            width=40,
            height=12,
            exportselection=False,
        )
        preset_list.pack(fill=tk.BOTH, expand=True)

        # 表示項目とプリセットの対応を保持する。
        preset_items: list[Preset] = []

        def refresh_preset_list() -> None:
            """プリセット一覧を更新する。"""
            preset_list.delete(0, tk.END)
            preset_items.clear()

            for preset in load_official_presets():
                preset_list.insert(
                    tk.END,
                    f"[公式] {preset.name}",
                )
                preset_items.append(preset)

            for preset in load_presets(Path(self.file_path.get())):
                preset_list.insert(
                    tk.END,
                    f"[ユーザー] {preset.name}",
                )
                preset_items.append(preset)

        refresh_preset_list()

        if preset_items:
            preset_list.selection_set(0)

        def apply() -> None:
            selection = preset_list.curselection()

            if not selection:
                self._show_message(
                    "未選択",
                    "プリセットを選択してください。",
                )
                return

            preset = preset_items[selection[0]]

            try:
                new_config = apply_preset(
                    self.display_config,
                    preset,
                )

                aliases = {
                    station.name: station.short_name
                    for station in self.railway.stations
                    if station.short_name
                }

                save_station_settings(
                    Path(self.file_path.get()),
                    aliases,
                    new_config,
                )

            except (OSError, ValueError) as exc:
                self._show_message(
                    "プリセット適用エラー",
                    f"プリセットを適用できませんでした。\n\n{exc}",
                )
                return

            self.display_config = new_config
            self.timetable_preview.display_config = new_config
            self.timetable_preview.redraw()

            dialog.destroy()

        def save_current_preset() -> None:
            """現在の表示設定をユーザープリセットとして保存する。"""
            name = simpledialog.askstring(
                "プリセット保存",
                "プリセット名を入力してください。",
                parent=dialog,
            )

            if name is None:
                return

            name = name.strip()

            if not name:
                self._show_message(
                    "入力エラー",
                    "プリセット名を入力してください。",
                )
                return

            try:
                path = Path(self.file_path.get())

                # 最新のユーザープリセットを読み込む。
                current_presets = load_presets(path)

                new_preset = Preset(
                    id=secrets.token_hex(8),
                    name=name,
                    base_preset_id=None,
                    config=self.display_config,
                )

                save_presets(
                    path,
                    current_presets + [new_preset],
                )

                refresh_preset_list()

                # 保存したプリセットを選択する。
                preset_list.selection_clear(0, tk.END)
                preset_list.selection_set(tk.END)
                preset_list.see(tk.END)

            except (OSError, ValueError) as exc:
                self._show_message(
                    "プリセット保存エラー",
                    f"プリセットを保存できませんでした。\n\n{exc}",
                )

        def select_index(index: int) -> None:
            preset_list.selection_clear(0, tk.END)
            preset_list.selection_set(index)
            preset_list.see(index)

        def import_presets() -> None:
            """選んだJSONのプリセットを、ユーザープリセットに追加する。"""
            file_name = filedialog.askopenfilename(
                parent=dialog,
                title="プリセットファイルを読み込む",
                filetypes=[("プリセットJSON", "*.json")],
            )

            if not file_name:
                return

            try:
                path = Path(self.file_path.get())
                imported = load_presets_file(Path(file_name))

                if not imported:
                    self._show_message(
                        "読み込み",
                        "ファイルにプリセットがありません。",
                    )
                    return

                current_presets = load_presets(path)
                save_presets(
                    path,
                    merge_presets(current_presets, imported),
                )
                refresh_preset_list()

            except (OSError, ValueError) as exc:
                self._show_message(
                    "プリセット読み込みエラー",
                    f"プリセットを読み込めませんでした。\n\n{exc}",
                )
                return

            select_index(len(preset_items) - len(imported))

        def overwrite_selected_preset() -> None:
            """選択中のユーザープリセットを、現在の設定で置き換える。"""
            selection = preset_list.curselection()

            if not selection:
                self._show_message(
                    "未選択",
                    "プリセットを選択してください。",
                )
                return

            index = selection[0]

            if index < len(load_official_presets()):
                self._show_message(
                    "上書きできません",
                    "公式プリセットは上書きできません。",
                )
                return

            preset = preset_items[index]

            if not messagebox.askyesno(
                "上書き保存",
                f"「{preset.name}」を現在の設定で上書きしますか？",
                parent=dialog,
            ):
                return

            try:
                path = Path(self.file_path.get())
                save_presets(
                    path,
                    overwrite_preset(
                        load_presets(path),
                        preset.id,
                        self.display_config,
                    ),
                )
                refresh_preset_list()

            except (OSError, ValueError) as exc:
                self._show_message(
                    "プリセット保存エラー",
                    f"プリセットを保存できませんでした。\n\n{exc}",
                )
                return

            select_index(index)

        def selected_user_preset() -> tuple[int, Preset] | None:
            """選択中のユーザープリセットと、その位置を返す。"""
            selection = preset_list.curselection()

            if not selection:
                self._show_message(
                    "未選択",
                    "プリセットを選択してください。",
                )
                return None

            index = selection[0]

            if index < len(load_official_presets()):
                self._show_message(
                    "変更できません",
                    "公式プリセットは名前の変更や削除ができません。",
                )
                return None

            return index, preset_items[index]

        def rename_selected_preset() -> None:
            """選択中のユーザープリセットの名前を変更する。"""
            selected = selected_user_preset()

            if selected is None:
                return

            index, preset = selected
            new_name = simpledialog.askstring(
                "名前の変更",
                "新しいプリセット名を入力してください。",
                initialvalue=preset.name,
                parent=dialog,
            )

            if new_name is None:
                return

            try:
                path = Path(self.file_path.get())
                save_presets(
                    path,
                    rename_preset(load_presets(path), preset.id, new_name),
                )
                refresh_preset_list()

            except (OSError, ValueError) as exc:
                self._show_message(
                    "名前の変更エラー",
                    f"名前を変更できませんでした。\n\n{exc}",
                )
                return

            select_index(index)

        def delete_selected_preset() -> None:
            """選択中のユーザープリセットを、確認のうえ削除する。"""
            selected = selected_user_preset()

            if selected is None:
                return

            _, preset = selected

            if not messagebox.askyesno(
                "削除",
                f"「{preset.name}」を削除しますか？\n元に戻せません。",
                default=messagebox.NO,
                parent=dialog,
            ):
                return

            try:
                path = Path(self.file_path.get())
                save_presets(
                    path,
                    delete_preset(load_presets(path), preset.id),
                )
                refresh_preset_list()

            except (OSError, ValueError) as exc:
                self._show_message(
                    "削除エラー",
                    f"プリセットを削除できませんでした。\n\n{exc}",
                )

        file_button_frame = ttk.Frame(container)
        file_button_frame.pack(
            fill=tk.X,
            pady=(10, 0),
        )

        ttk.Button(
            file_button_frame,
            text="ファイルから読み込む",
            command=import_presets,
        ).pack(side=tk.LEFT)

        ttk.Button(
            file_button_frame,
            text="上書き保存",
            command=overwrite_selected_preset,
        ).pack(side=tk.LEFT, padx=(8, 0))

        ttk.Button(
            file_button_frame,
            text="名前を変更",
            command=rename_selected_preset,
        ).pack(side=tk.LEFT, padx=(8, 0))

        ttk.Button(
            file_button_frame,
            text="削除",
            command=delete_selected_preset,
        ).pack(side=tk.LEFT, padx=(8, 0))

        button_frame = ttk.Frame(container)
        button_frame.pack(
            fill=tk.X,
            pady=(10, 0),
        )

        ttk.Button(
            button_frame,
            text="現在の設定を保存",
            command=save_current_preset,
        ).pack(side=tk.LEFT)

        ttk.Button(
            button_frame,
            text="適用",
            command=apply,
        ).pack(side=tk.RIGHT)

        ttk.Button(
            button_frame,
            text="閉じる",
            command=dialog.destroy,
        ).pack(side=tk.RIGHT, padx=(0, 8))

        preset_list.bind(
            "<Double-Button-1>",
            lambda _event: apply(),
        )

        dialog.update_idletasks()

        root_x = self.root.winfo_rootx()
        root_y = self.root.winfo_rooty()
        root_width = self.root.winfo_width()
        root_height = self.root.winfo_height()

        dialog_width = dialog.winfo_reqwidth()
        dialog_height = dialog.winfo_reqheight()

        x = root_x + (root_width - dialog_width) // 2
        y = root_y + (root_height - dialog_height) // 2

        dialog.geometry(
            f"+{x}+{y}"
        )

        dialog.grab_set()

    def _open_station_alias_editor(self) -> None:
        """駅略称の編集ウィンドウを開く。"""
        if self.railway is None:
            self._show_message(
                "未読み込み",
                "先にOuDiaSecondファイルを読み込んでください。",
            )
            return

        try:
            station_no_mark_settings = load_station_no_mark(
                Path(self.file_path.get())
            )
        except (OSError, ValueError) as exc:
            self._show_message(
                "設定読み込みエラー",
                f"無印設定を読み込めませんでした。\n\n{exc}",
            )
            return

        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title("駅略称設定")
        dialog.transient(self.root)

        container = ttk.Frame(dialog, padding=12)
        container.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            container,
            text="略称を空欄にすると、正式駅名が使用されます。",
        ).pack(anchor=tk.W, pady=(0, 8))

        # 駅数が多い場合に備えてスクロール可能にする
        canvas = tk.Canvas(container, highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            container,
            orient=tk.VERTICAL,
            command=canvas.yview,
        )
        rows_frame = ttk.Frame(canvas)

        rows_frame.bind(
            "<Configure>",
            lambda _event: canvas.configure(
                scrollregion=canvas.bbox("all")
            ),
        )

        canvas_window = canvas.create_window(
            (0, 0),
            window=rows_frame,
            anchor=tk.NW,
        )

        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(
                canvas_window,
                width=event.width,
            ),
        )

        entries: list[
            tuple[Station, tk.Entry, tk.BooleanVar]
        ] = []

        # 同名駅は同じ略称を共有する。
        alias_vars: dict[str, tk.StringVar] = {}
        dialog._alias_vars = alias_vars  # StringVarがGCされないよう保持する

        for row, station in enumerate(self.railway.stations):
            ttk.Label(
                rows_frame,
                text=station.name,
                width=20,
            ).grid(
                row=row,
                column=0,
                sticky=tk.W,
                padx=(0, 8),
                pady=3,
            )

            # 最初に出現した駅の略称を初期値として採用する。
            if station.name not in alias_vars:
                alias_vars[station.name] = tk.StringVar(
                    value=station.short_name
                )

            # 同名駅では同じStringVarを共有する。
            entry = ttk.Entry(
                rows_frame,
                textvariable=alias_vars[station.name],
            )
            entry.grid(
                row=row,
                column=1,
                sticky=tk.EW,
                pady=3,
            )

            no_mark_var = tk.BooleanVar(
                value=station_no_mark_settings.get(
                    station.name,
                    station.is_no_mark,
                )
            )
            ttk.Checkbutton(
                rows_frame,
                text="無印",
                variable=no_mark_var,
            ).grid(
                row=row,
                column=2,
                sticky=tk.W,
                padx=(8, 0),
                pady=3,
            )

            entries.append((station, entry, no_mark_var))

        rows_frame.columnconfigure(1, weight=1)

        button_frame = ttk.Frame(container)
        button_frame.pack(
            fill=tk.X,
            pady=(10, 0),
        )

        def save() -> None:
            aliases = {
                station.name: entry.get().strip()
                for station, entry, _no_mark_var in entries
            }

            station_no_mark = {
                station.name: no_mark_var.get()
                for station, _entry, no_mark_var in entries
            }

            try:
                save_station_settings(
                    Path(self.file_path.get()),
                    aliases,
                    self.display_config,
                    station_no_mark=station_no_mark,
                )
            except (OSError, ValueError) as exc:
                self._show_message(
                    "保存エラー",
                    f"駅設定を保存できませんでした。\n\n{exc}",
                )
                return

            for station, entry, no_mark_var in entries:
                station.short_name = entry.get().strip()
                station.is_no_mark = no_mark_var.get()

            selected_index = self.station_combo.current()
            self._update_station_list()

            if (
                0 <= selected_index < len(self.railway.stations)
            ):
                self.station_combo.current(selected_index)
                self.selected_station = (
                    self.railway.stations[selected_index]
                )
                self.selected_station_text.set(
                    self.selected_station.name
                )
                self._generate_timetable()

            dialog.destroy()

        ttk.Button(
            button_frame,
            text="保存",
            command=save,
        ).pack(side=tk.RIGHT)

        ttk.Button(
            button_frame,
            text="キャンセル",
            command=dialog.destroy,
        ).pack(side=tk.RIGHT, padx=(0, 8))

        dialog.update_idletasks()

        # メインウィンドウの位置・サイズを基準に配置する
        self.root.update_idletasks()

        dialog_width = dialog.winfo_reqwidth()
        dialog_height = dialog.winfo_reqheight()

        root_x = self.root.winfo_rootx()
        root_y = self.root.winfo_rooty()
        root_width = self.root.winfo_width()
        root_height = self.root.winfo_height()

        x = root_x + (root_width - dialog_width) // 2
        y = root_y + (root_height - dialog_height) // 2

        # 画面の表示範囲からはみ出さないように調整する
        screen_width = dialog.winfo_screenwidth()
        screen_height = dialog.winfo_screenheight()

        x = max(0, min(x, screen_width - dialog_width))
        y = max(0, min(y, screen_height - dialog_height))

        dialog.geometry(
            f"{dialog_width}x{dialog_height}+{x}+{y}"
        )

        dialog.deiconify()
        dialog.update()

        dialog.grab_set()


    def _show_message(
        self,
        title: str,
        message: str,
    ) -> None:
        """メインウィンドウの近くにメッセージを表示する。"""
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.resizable(False, False)

        label = tk.Label(
            dialog,
            text=message,
            justify=tk.LEFT,
            padx=20,
            pady=20,
        )
        label.pack()

        button = tk.Button(
            dialog,
            text="OK",
            width=10,
            command=dialog.destroy,
        )
        button.pack(pady=(0, 15))

        dialog.update_idletasks()

        x = (
            self.root.winfo_x()
            + (self.root.winfo_width() - dialog.winfo_width()) // 2
        )
        y = (
            self.root.winfo_y()
            + (self.root.winfo_height() - dialog.winfo_height()) // 2
        )

        dialog.geometry(f"+{x}+{y}")

        dialog.grab_set()
        button.focus_set()
        dialog.bind("<Return>", lambda _event: dialog.destroy())


    def _save_display_config(self) -> None:
        """表示設定を設定ファイルへ保存する。"""
        if self.railway is None:
            return

        try:
            aliases = {
                station.name: station.short_name
                for station in self.railway.stations
                if station.short_name
            }

            save_station_settings(
                Path(self.file_path.get()),
                aliases,
                self.display_config,
            )
        except (OSError, ValueError) as exc:
            self._show_message(
                "表示設定保存エラー",
                f"表示設定を保存できませんでした。\n\n{exc}",
            )


def main() -> None:
    """アプリケーションを起動する。"""
    root = tk.Tk()
    MainWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
