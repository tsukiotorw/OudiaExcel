# TimetableDisplayConfig 設定項目一覧

最終更新：2026年12月29日

## 1. 目的

OuDiaExcelの駅時刻表表示設定を管理する `TimetableDisplayConfig` について、設定項目とその内容を整理する。

本ドキュメントは、表示設定プリセット機能（Step4）の設計・実装資料として使用する。

## 2. 基本方針

- Pythonのフィールド名は変更しない。
- 日本語名称は、設定項目の意味を人間が理解しやすくするために使用する。
- 本一覧の「現行」の項目は、`dataclasses.fields(TimetableDisplayConfig)` の実測に基づく全77フィールドである。
- Web版のみに存在する項目は、現行フィールドと区別し、3.11「共通設定に取り込まない項目」に記載する。
- 設定値や既存の動作仕様は、本ドキュメントでは変更しない。
- 「`None`の意味」列は、Windowsプレビューを基準に項目ごとに定義する（5章に記載）。`None`を取る項目は「5章参照」と記す。`None`を取らない項目は「―」と記す。

### 列の定義

| 列 | 内容 |
|---|---|
| フィールド名（日本語名称） | Pythonフィールド名と日本語名称 |
| 型 | 実際の型 |
| デフォルト | 実際の既定値。`factory:X` は `default_factory=X` |
| 分類 | デザイン／ダイヤ固有／要検討 |
| プリセット | 対象／対象外（v2での方針。対象外は適用時に現在値を保持） |
| 参照・依存 | フォールバック元、モードで参照する項目 |
| `None`の意味 | 5章を参照 |
| 備考 | 未使用、旧互換、ダイアログ・Webの状況 |

## 3. 設定項目一覧

### 3.1 列車種別ごとの設定（種別インデックスをキーとする6項目）

キーは列車種別の**インデックス**（`dict[int, …]`）。`.oud2`内の並び順に依存するため、別のダイヤへ適用すると意味がずれる。公式・ユーザーを問わず、プリセット適用の対象外とする。

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `train_type_colors`（列車種別の文字色） | `dict[int, str]` | `factory:dict` | ダイヤ固有 | 対象外 | `get_train_type_color`。各フォント解決の最後に上書き | ― | Webは`train_type_colors`（キーは文字列で保存、復元時に整数化） |
| `train_type_fills`（列車種別の背景色） | `dict[int, str]` | `factory:dict` | ダイヤ固有 | 対象外 | `get_entry_fill`より優先される箇所あり | ― | |
| `train_type_visible`（列車種別の凡例表示） | `dict[int, bool]` | `factory:dict` | ダイヤ固有 | 対象外 | 凡例の対象種別 | ― | 旧名称「表示有無」は不正確。Web名は`train_type_legend_visible` |
| `train_type_column_visible`（列車欄の列車種別表示） | `dict[int, bool]` | `factory:dict` | ダイヤ固有 | 対象外 | `display_layout.py`のレイアウト決定 | ― | |
| `train_type_minute_highlight_enabled`（分強調の有効・無効） | `dict[int, bool]` | `factory:dict` | ダイヤ固有 | 対象外 | `get_train_type_minute_highlight_fill` | ― | |
| `train_type_minute_highlight_fills`（分強調の背景色） | `dict[int, str]` | `factory:dict` | ダイヤ固有 | 対象外 | `get_train_type_minute_highlight_fill` | ― | |

### 3.2 列車欄の表示位置・表示方式

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `destination_position`（行先の表示位置） | `str` | `"top"` | デザイン | 対象 | `top`／`bottom` | ― | |
| `train_type_position`（列車種別の表示位置） | `str` | `"top"` | デザイン | 対象 | `top`／`bottom` | ― | |
| `metadata_order`（行先・列車種別の表示順） | `str` | `"destination_first"` | デザイン | 対象 | `destination_first`／`train_type_first` | ― | |
| `hour_column_mode`（時刻欄の表示方式） | `str` | `"separate"` | デザイン | 対象 | `separate`／`center` | ― | |
| `striped_train_fill`（列車欄の交互背景色の適用先） | `str` | `"both"` | デザイン | 対象 | `none`／`both`／`metadata`／`minute`。`is_striped_train_fill_for_metadata`／`_for_minute`で適用先を判定 | ― | 旧bool値は読み込み時に文字列へ正規化される |

### 3.3 罫線設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `title_border`（タイトルの罫線） | `BorderConfig` | `factory:BorderConfig` | デザイン | 対象 | | ― | |
| `header_border`（ヘッダーの罫線） | `BorderConfig` | `factory:BorderConfig` | デザイン | 対象 | | ― | |
| `hour_border`（時刻欄の罫線） | `BorderConfig` | `factory:BorderConfig` | デザイン | 対象 | | ― | |
| `train_border`（列車欄の罫線） | `BorderConfig` | `factory:BorderConfig` | デザイン | 対象 | | ― | |
| `train_separator`（列車欄の区切り罫線） | `BorderSideConfig` | `factory:BorderSideConfig` | デザイン | 対象 | | ― | Webでは`train_minute_border`（分欄上側罫線）から変換 |
| `legend_border`（凡例の罫線） | `BorderConfig` | `factory:BorderConfig` | デザイン | 対象 | | ― | |

#### BorderConfig の内部設定

| フィールド名 | 型 | デフォルト | 備考 |
|---|---|---|---|
| `top`（上罫線） | `BorderSideConfig` | `factory:BorderSideConfig` | |
| `bottom`（下罫線） | `BorderSideConfig` | `factory:BorderSideConfig` | |
| `left`（左罫線） | `BorderSideConfig` | `factory:BorderSideConfig` | |
| `right`（右罫線） | `BorderSideConfig` | `factory:BorderSideConfig` | |

#### BorderSideConfig の内部設定

| フィールド名 | 型 | デフォルト | 設定内容 |
|---|---|---|---|
| `enabled`（罫線の有効・無効） | `bool` | `False` | その罫線を表示するか |
| `color`（罫線の色） | `str` | `"000000"` | 罫線の色 |
| `style`（罫線の種類） | `str` | `"thin"` | 罫線スタイル |

### 3.4 タイトル設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `title_fill`（タイトルの背景色） | `str \| None` | `None` | デザイン | 対象 | | 5章参照 | `None`は塗りなし。WebのCSS黒背景も廃止済み |
| `title_font_color`（タイトルの文字色） | `str` | `"000000"` | デザイン | 対象 | | ― | |
| `title_font_name`（タイトルのフォント） | `str` | `"源ノ角ゴシック JP"` | デザイン | 対象 | | ― | |
| `title_font_size`（タイトルの文字サイズ） | `int` | `14` | デザイン | 対象 | | ― | ダイアログは6〜72。保存・復元では範囲検証なし |

### 3.5 ヘッダー設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `up_header_text`（上りヘッダー文字列） | `str` | `"上り"` | デザイン | 対象 | | ― | |
| `down_header_text`（下りヘッダー文字列） | `str` | `"下り"` | デザイン | 対象 | | ― | |
| `header_fill`（ヘッダーの背景色・共通） | `str \| None` | `None` | デザイン | 対象 | 方向別色が未設定のとき使用 | 5章参照 | 方向別→共通→`D9EAD3`の順で補う。 |
| `up_header_fill`（上りヘッダーの背景色） | `str \| None` | `None` | デザイン | 対象 | 設定されていれば`header_fill`より優先 | 5章参照 | |
| `down_header_fill`（下りヘッダーの背景色） | `str \| None` | `None` | デザイン | 対象 | 同上 | 5章参照 | |
| `header_font_color`（ヘッダーの文字色） | `str` | `"FAFAFA"` | デザイン | 対象 | | ― | |
| `header_font_name`（ヘッダーのフォント） | `str` | `"源ノ角ゴシック JP Heavy"` | デザイン | 対象 | | ― | |
| `header_font_size`（ヘッダーの文字サイズ） | `int` | `12` | デザイン | 対象 | | ― | |

### 3.6 時刻表本体の設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `timetable_fill`（時刻表の基本背景色・共通） | `str` | `"FAFAFA"` | デザイン | 対象 | 上り背景のフォールバック（`get_up_timetable_fill`） | ― | 旧共通値。ダイアログに入力欄なし。Webも入力欄なし（プリセット適用で取り込み、保持する） |
| `timetable_alt_fill`（時刻表の交互背景色・共通） | `str` | `"C8E6C9"` | デザイン | 対象 | 同上 | ― | 同上 |
| `up_timetable_fill`（上り基本背景色） | `str` | `"FAFAFA"` | デザイン | 対象 | 既定値と異なるときのみ専用値が優先 | ― | 既定値と同値の指定は共通値と区別できない |
| `up_timetable_alt_fill`（上り交互背景色） | `str` | `"C8E6C9"` | デザイン | 対象 | 同上 | ― | |
| `down_timetable_fill`（下り基本背景色） | `str` | `"FAFAFA"` | デザイン | 対象 | `get_entry_fill`が直接参照（共通値にはフォールバックしない） | ― | 上りと下りで非対称 |
| `down_timetable_alt_fill`（下り交互背景色） | `str` | `"C8E6C9"` | デザイン | 対象 | 同上 | ― | |
| `timetable_border_color`（時刻表の標準罫線色） | `str` | `"FAFAFA"` | デザイン（用途未確認） | 対象 | | ― | 調査対象コードから参照が見つかっていない。削除せず保持する |
| `timetable_border_width`（時刻表の標準罫線幅） | `str` | `"thin"` | デザイン（用途未確認） | 対象 | | ― | 同上 |

### 3.7 時刻欄の設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `hour_fill`（時刻欄の背景色） | `str \| None` | `None` | デザイン | 対象 | | 5章参照 | 時刻表本体の背景色で補う。WebのCSS黒背景は廃止済み |
| `hour_font_color`（時刻欄の文字色） | `str` | `"000000"` | デザイン | 対象 | | ― | |
| `hour_font_name`（時刻欄のフォント） | `str` | `"源ノ角ゴシック JP Heavy"` | デザイン | 対象 | | ― | |
| `hour_font_size`（時刻欄の文字サイズ） | `int` | `10` | デザイン | 対象 | | ― | |

### 3.8 列車欄の設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `train_fill`（列車欄の背景色） | `str \| None` | `None` | デザイン | 対象 | `striped_train_fill`の適用先と組み合わせて`get_entry_fill`が決定 | 5章参照 | Webは色＋有効フラグ（`train_fill_enabled`）で表現 |
| `train_font_color`（列車欄の基本文字色） | `str` | `"000000"` | デザイン | 対象 | 個別フォント色のフォールバック先 | ― | |
| `train_column_width`（列車欄の幅） | `float` | `7.0` | デザイン | 対象 | | ― | ダイアログ・Webとも1〜50（0.5刻み） |
| `train_upper_row_height`（列車欄の上段の高さ） | `float` | `18.0` | デザイン | 対象 | | ― | 1〜100（0.5刻み） |
| `train_lower_row_height`（列車欄の下段の高さ） | `float` | `20.0` | デザイン | 対象 | | ― | 1〜100（0.5刻み） |
| `minute_font_color`（分の文字色） | `str \| None` | `None` | デザイン | 対象 | 未設定（`None`または空）なら`minute_color_mode`で決定 | 5章参照 | 種別色がある種別は種別色が優先 |
| `use_train_type_short_name`（列車種別の略称使用） | `bool` | `False` | デザイン | 対象 | 略称の存在は路線の種別データに依存 | ― | 表示方式の設定。略称データ自体はプリセットに含まれない |
| `show_destination`（行先の表示有無） | `bool` | `True` | デザイン | 対象 | | ― | |
| `show_destination_legend`（行先凡例の表示有無） | `bool` | `True` | デザイン | 対象 | 方向別の表示項目（3.10）にも依存 | ― | 駅略称・無印の行先凡例を制御 |

### 3.9 列車欄のフォント設定

`*_font_mode` は、他項目のフォント設定を参照する方式を選ぶ。参照先と解決順は4.2を参照。

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `metadata_font_name`（行先・列車種別の基本フォント） | `str` | `"源ノ角ゴシック JP"` | デザイン | 対象 | `destination_*`／`train_type_*`が`None`のときのフォールバック先 | ― | |
| `metadata_font_size`（行先・列車種別の基本文字サイズ） | `int` | `6` | デザイン | 対象 | 同上 | ― | |
| `minute_font_name`（分のフォント） | `str` | `"源ノ角ゴシック JP"` | デザイン | 対象 | | ― | |
| `minute_font_size`（分の文字サイズ） | `int` | `10` | デザイン | 対象 | | ― | |
| `destination_font_name`（行先のフォント） | `str \| None` | `None` | デザイン | 対象 | `None`なら`metadata_font_name` | 5章参照 | |
| `destination_font_size`（行先の文字サイズ） | `int \| None` | `None` | デザイン | 対象 | `None`なら`metadata_font_size` | 5章参照 | |
| `destination_font_color`（行先の文字色） | `str \| None` | `None` | デザイン | 対象 | `None`なら`train_font_color` | 5章参照 | |
| `destination_font_mode`（行先のフォント設定方式） | `str` | `"independent"` | デザイン | 対象 | `independent`／`train_type` | ― | |
| `train_type_font_name`（列車種別のフォント） | `str \| None` | `None` | デザイン | 対象 | `None`なら`metadata_font_name` | 5章参照 | |
| `train_type_font_size`（列車種別の文字サイズ） | `int \| None` | `None` | デザイン | 対象 | `None`なら`metadata_font_size` | 5章参照 | |
| `train_type_font_color`（列車種別の文字色） | `str \| None` | `None` | デザイン | 対象 | `None`なら`train_font_color` | 5章参照 | |
| `train_type_font_mode`（列車種別のフォント設定方式） | `str` | `"independent"` | デザイン | 対象 | `independent`／`destination` | ― | |
| `minute_font_mode`（分のフォント設定方式） | `str` | `"independent"` | デザイン | 対象 | `independent`／`destination`／`train_type` | ― | |

### 3.10 凡例設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `show_legend`（凡例の表示有無） | `bool` | `True` | デザイン | 対象 | | ― | ダイアログに入力欄なし。プレビュー・Excel・Webで参照 |
| `show_train_type_legend`（列車種別凡例の表示有無） | `bool` | `True` | デザイン | 対象 | | ― | |
| `show_up_destination_legend`（上り行先凡例の表示有無） | `bool` | `True` | デザイン | 対象 | `show_destination_legend`と併せて判定 | ― | |
| `show_down_destination_legend`（下り行先凡例の表示有無） | `bool` | `True` | デザイン | 対象 | 同上 | ― | |
| `legend_label_fill`（凡例ラベルの背景色） | `str` | `"000000"` | デザイン | 対象 | | ― | |
| `legend_fill`（凡例本体の背景色） | `str` | `"FAFAFA"` | デザイン | 対象 | | ― | |
| `legend_font_color`（凡例本体の文字色） | `str` | `"000000"` | デザイン | 対象 | | ― | |
| `legend_label_font_name`（凡例ラベルのフォント） | `str` | `"源ノ角ゴシック JP Heavy"` | デザイン | 対象 | | ― | |
| `legend_font_name`（凡例本体のフォント） | `str` | `"源ノ角ゴシック JP"` | デザイン | 対象 | | ― | |
| `legend_label_font_size`（凡例ラベルの文字サイズ） | `int` | `8` | デザイン | 対象 | | ― | |
| `legend_font_size`（凡例本体の文字サイズ） | `int` | `8` | デザイン | 対象 | | ― | |
| `legend_label_font_color`（凡例ラベルの文字色） | `str` | `"FAFAFA"` | デザイン | 対象 | | ― | |
| `legend_row_height`（凡例の行の高さ） | `float` | `24.2` | デザイン | 対象 | | ― | ダイアログは10.0〜100.0（0.1刻み） |

### 3.11 共通設定に取り込まない項目

Web版にのみ存在する項目のうち、共通設定に取り込まないものを記載する。

`minute_color_mode`は、現在の`TimetableDisplayConfig`に追加済みの正式なフィールドである。77フィールドの内数として扱う。

#### 共通設定に取り込まないWeb項目

| Web項目 | 理由 |
|---|---|
| `train_fill_enabled` | フォーム上の表現。`False`のとき`train_fill`は`None`、`True`のとき色。共通設定では「色または`None`」で表す。無効化後も色欄に前の色を残す動作は、フォームの一時状態として扱う |
| `show_station_legend` | Windowsの`show_destination_legend`（ダイアログの入力欄「駅略称の行先凡例を表示する」）が同じ機能を担っているため。Web側の旧コードは除去済み。既存JSONのキーは未使用項目として無視する |

## 4. 設定項目間の依存関係

### 4.1 塗りつぶし

- `striped_train_fill`は4値（`none`／`both`／`metadata`／`minute`）で、交互色を行先・種別欄（metadata）と分欄のどちらに適用するかを決める。
- `get_entry_fill`は、metadata適用時は方向別の基本色・交互色を返す。適用しない場合は`train_fill`が`None`でなければそれを優先し、`None`なら方向別基本色を使う。
- 上りは`get_up_timetable_fill`を通る。上り専用値が既定値のままなら共通値（`timetable_fill`／`timetable_alt_fill`）にフォールバックする。下りは`down_*`を直接使い、共通値を参照しない（非対称）。
- `train_type_fills`は、出力側でエントリー背景色より優先される箇所がある。

### 4.2 フォント

- `get_entry_font_settings(item, train_type_index)`は、`*_font_mode`をたどって参照先の独立設定を解決する。
  - `destination`は`train_type`を、`train_type`は`destination`を、`minute`は`destination`または`train_type`を参照できる。
  - `independent`、許可外の値、参照の循環は、その項目自身の独立設定にフォールバックする。
- 個別設定が`None`のときのフォールバック：
  - `destination_*`・`train_type_*` → `metadata_font_name`、`metadata_font_size`、`train_font_color`
  - `minute_*` → `minute_font_name`、`minute_font_size`、`minute_font_color`。分色が未設定（`None`または空）なら`minute_color_mode`で決める（3.11ではなく3.12参照）。
- 最後に`train_type_colors[train_type_index]`があれば、その色で解決済みの文字色を上書きする。

### 4.3 メソッド（JSON保存対象外）

`TimetableDisplayConfig`のメソッドは7件。クラス内に`@property`はない。

| メソッド名 | 内容 |
|---|---|
| `get_train_type_color()` | 指定した列車種別の文字色を取得する |
| `get_entry_font_settings()` | 列車欄の項目に適用するフォント名・サイズ・色を取得する |
| `get_up_timetable_fill()` | 上りの基本背景色・交互背景色を取得する（共通値へのフォールバックを含む） |
| `is_striped_train_fill_for_metadata()` | 交互背景色をmetadata（行先・種別欄）に適用するかを返す |
| `is_striped_train_fill_for_minute()` | 交互背景色を分欄に適用するかを返す |
| `get_entry_fill()` | 列車欄の背景色を取得する |
| `get_train_type_minute_highlight_fill()` | 列車種別ごとの分強調の背景色を取得する |

### 4.4 旧資料からの更新履歴

差分調査（基準コミット `d5bcbc5`）に基づく旧資料からの主な修正。

| 内容 | 変更 |
|---|---|
| 列車種別ごとの設定 | 4項目→6項目（分強調2項目を追加） |
| `train_type_visible`の日本語名称 | 「表示有無」→「凡例表示」 |
| `striped_train_fill` | `bool`／`True`→`str`／`"both"`（4値） |
| 追加したフィールド | 方向別ヘッダー色2、方向別時刻表色4、列車欄の寸法3、凡例表示4、分強調2 |
| メソッド | 3件→7件 |
| 備考の追加 | `timetable_border_*`は用途未確認。`timetable_fill`系は旧共通値 |
| `minute_color_mode` | 共通設定モデルに追加し、現行77フィールドに含める |
| 分類の確定 | `use_train_type_short_name`を「デザイン／プリセット対象」に確定 |

## 5. `None`の描画仕様

**基準はWindowsプレビュー**とする。
ExcelとWebプレビューは、Windowsプレビューの現行処理に揃える。

P2.1およびP2.2で、Windowsプレビュー・Excel・Webプレビューへの反映を進め、以下の仕様を実装済み。

### 5.1 項目別仕様

| 項目 | `None`のときの採用値 | Excel | Webプレビュー |
|---|---|---|---|
| `title_fill` | 塗りなし（白を指定したものとして扱わない） | 塗りなし | CSSの黒背景を廃止済み |
| `header_fill`、`up_header_fill`、`down_header_fill` | 方向別 → 共通 → `D9EAD3` の順で補う | 反映済み | 反映済み |
| `hour_fill` | 時刻表本体の背景色（Windowsの現行処理に従う） | Windowsの現行処理に合わせる | CSSの黒背景を廃止し、時刻表本体の背景色を使用 |
| `train_fill` | 単一のフォールバック色にしない。Windowsの`get_entry_fill`の優先順位・条件分岐に従う | 反映済み | 反映済み |
| `minute_font_color` | `minute_color_mode`により決定 | 反映済み | 反映済み |
| `*_font_name`、`*_font_size`、`*_font_color`（行先・列車種別） | 5.2を参照 | 反映済み | 反映済み |
| 上り・下りの時刻表背景色 | `get_up_timetable_fill`などWindowsの現行処理に従う | 反映済み | 反映済み |

### 5.2 フォント項目

- `None`、空文字、`0`の扱いは、Windowsの現行処理（`get_entry_font_settings`、未設定ならフォールバック先を使う）に従う。
- Webの表示設定のデフォルト値は`TimetableDisplayConfig()`に統一する。
- ExcelとWebは、可能な限り共通の解決処理（`get_entry_font_settings`）を使う。

### 5.3 列車種別ごとの辞書

対象は`train_type_colors`、`train_type_fills`、`train_type_minute_highlight_fills`。

- 辞書が`None`、`{}`、該当キーなし、値が`None`のいずれでも、取得できなければ通常の表示色・背景色（デフォルト値）を使う。
- 例外処理の新設や、Windowsの現行挙動を変える変更は行わない。

### 5.4 凡例

- 列車種別凡例の項目の文字色は、種別色がなければ通常の列車文字色（デフォルト値）を使う。
- 凡例の背景色、ラベル背景色、文字色は、Windowsの現行処理に従う。

### 5.5 実装状況

- `title_fill`、`header_fill`、`hour_fill`などの`None`の描画仕様は、Windowsプレビュー・Excel・Webへの反映を実施済み。
- `minute_color_mode`による分の文字色の決定も、共通モデル・Windows・Web・Excelに反映済み。
- Webでは表示設定のデフォルト値を`TimetableDisplayConfig()`に統一し、独自の初期値による差異を解消済み。
- 実際の表示品質やWindows版との細部の見た目の比較は、必要に応じて引き続き確認する。

### 5.6 `striped_train_fill`の適用先

| `striped_train_fill` | 行先・種別の行 | 分の行 |
|---|---|---|
| `none` | 交互なし | 交互なし |
| `both` | 交互 | 交互 |
| `metadata` | 交互 | 交互なし |
| `minute` | 交互なし | 交互 |

- Windowsプレビュー（P2.1b）、Excel（P2.1c）、Web（P2.2a）に反映済み。
- `minute`モードでは分の行のみが交互背景になる。
- `metadata`モードでは行先・種別の行のみが交互背景になる。
- 交互対象の行では、交互色が種別色・分強調色より優先される。

## 6. JSON保存・プリセットに関する確定事項

詳細な形式・検証ルールは、別資料「プリセットJSON v2仕様」で定める。

- プリセットは、ダイヤをまたぐ共通デザインとして使う。
- プリセット対象は、デザイン設定。駅略称・無印設定は含めない（`Preset.config`に含まれない）。
- 3.1の6項目は、公式・ユーザーを問わずプリセット適用の対象外（現在値を保持）。プリセットファイルにも含めない。
- 用途未確認の項目（`timetable_border_*`など）を含め、`TimetableDisplayConfig`のうちプリセット対象の全項目を書き出す。
- プリセット形式は`version: 2`のみ。v1は読み込み拒否する。v1からの自動移行は行わない。
- 除外項目（6項目）の定義は、`_TRAIN_TYPE_CONFIG_FIELDS`にまとめる。
- 未知項目の保持、検証ルール、欠落時の補完は、プリセットJSON v2仕様に従う。
- 適用時は独立した設定オブジェクトを返し、プリセットとの参照共有を避ける。
- `apply_preset(current_config, preset)`は公式・ユーザープリセット共通の適用処理とする。
- `apply_official_preset`は互換性のため残し、共通処理を呼び出す。

## 7. 開発状況

| 項目 | 状態 |
|---|---|
| `TimetableDisplayConfig`のフィールド確認 | 完了（77フィールド） |
| 設定項目一覧の更新（手順1） | 完了 |
| 公式プリセットの保持項目（6項目）のコメント・テスト整備 | 完了 |
| 共通設定モデルの仕様整理（手順2） | 完了（`minute_color_mode`を追加） |
| `None`の描画仕様の整理（手順3） | 仕様決定・主要実装完了 |
| プリセットJSON v2の仕様策定（手順4） | 完了 |
| プリセットJSON v2の検証・適用処理 | 実装済み |
| プリセット関連テスト | 実装済み |
| 京王電鉄風・JR東日本風デザインの具体値決定 | 未着手 |
| 公式プリセットJSONの具体的な設定値 | 未確定（現在は空） |

## 8. 今後の確認事項

- Web版とWindows版の見た目の比較を継続する。
- Excel出力の罫線・書式の細部を必要に応じて確認する。
- `timetable_border_color`、`timetable_border_width`の用途を引き続き確認する。現時点では削除せず保持する。
- 公式プリセット（京王電鉄風・JR東日本風）の具体的な設定値を決定する。
- Web版のプリセット機能は実装済み（Windows版の検証・適用処理を再利用）。
