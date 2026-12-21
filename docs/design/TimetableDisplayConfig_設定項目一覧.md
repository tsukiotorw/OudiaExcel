# TimetableDisplayConfig 設定項目一覧

最終更新：2026年12月（差分調査に基づく更新。基準コミット `d5bcbc5`）

## 1. 目的

OuDiaExcelの駅時刻表表示設定を管理する `TimetableDisplayConfig` について、設定項目とその内容を整理する。

本ドキュメントは、表示設定プリセット機能（Step4）の設計資料として使用する。

## 2. 基本方針

- Pythonのフィールド名は変更しない。
- 日本語名称は、設定項目の意味を人間が理解しやすくするために使用する。
- 本一覧の「現行」の項目は、`dataclasses.fields(TimetableDisplayConfig)` の実測（全76フィールド）に基づく。
- Web版のみに存在する項目は、現行フィールドと区別し、3.11「新規追加項目」に記載する。
- 設定値や既存の動作仕様は、本ドキュメントでは変更しない。
- 「`None`の意味」列は、Windowsプレビューを基準に項目ごとに定義する（5章に記載）。`None`を取る項目は「5章参照」と記す。`None`を取らない項目は「―」と記す。

### 列の定義

| 列 | 内容 |
|---|---|
| フィールド名（日本語名称） | Pythonフィールド名と日本語名称 |
| 型 | 実際の型（実測） |
| デフォルト | 実際の既定値（実測）。`factory:X` は `default_factory=X` |
| 分類 | デザイン／ダイヤ固有／要検討 |
| プリセット | 対象／対象外（v2での方針。対象外は適用時に現在値を保持） |
| 参照・依存 | フォールバック元、モードで参照する項目 |
| `None`の意味 | 5章を参照 |
| 備考 | 未使用、旧互換、ダイアログ・Webの状況 |

## 3. 設定項目一覧

### 3.1 列車種別ごとの設定（種別インデックスをキーとする6項目）

キーは列車種別の**インデックス**（`dict[int, …]`）。`.oud2`内の並び順に依存するため、別のダイヤへ適用すると意味がずれる。公式・ユーザーを問わず、プリセット適用の対象外とする（確定）。

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `train_type_colors`（列車種別の文字色） | `dict[int, str]` | `factory:dict` | ダイヤ固有 | 対象外 | `get_train_type_color`。各フォント解決の最後に上書き | ― | Webは`train_type_colors`（キーは文字列で保存、復元時に整数化） |
| `train_type_fills`（列車種別の背景色） | `dict[int, str]` | `factory:dict` | ダイヤ固有 | 対象外 | `get_entry_fill`より優先される箇所あり | ― | |
| `train_type_visible`（列車種別の凡例表示） | `dict[int, bool]` | `factory:dict` | ダイヤ固有 | 対象外 | 凡例の対象種別 | ― | 旧名称「表示有無」は不正確。Web名は`train_type_legend_visible` |
| `train_type_column_visible`（列車欄の列車種別表示） | `dict[int, bool]` | `factory:dict` | ダイヤ固有 | 対象外 | `display_layout.py`のレイアウト決定 | ― | |
| `train_type_minute_highlight_enabled`（分強調の有効・無効） | `dict[int, bool]` | `factory:dict` | ダイヤ固有 | 対象外 | `get_train_type_minute_highlight_fill` | ― | **旧資料に記載なし（追加）** |
| `train_type_minute_highlight_fills`（分強調の背景色） | `dict[int, str]` | `factory:dict` | ダイヤ固有 | 対象外 | `get_train_type_minute_highlight_fill` | ― | **旧資料に記載なし（追加）** |

### 3.2 列車欄の表示位置・表示方式

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `destination_position`（行先の表示位置） | `str` | `"top"` | デザイン | 対象 | `top`／`bottom` | ― | |
| `train_type_position`（列車種別の表示位置） | `str` | `"top"` | デザイン | 対象 | `top`／`bottom` | ― | |
| `metadata_order`（行先・列車種別の表示順） | `str` | `"destination_first"` | デザイン | 対象 | `destination_first`／`train_type_first` | ― | |
| `hour_column_mode`（時刻欄の表示方式） | `str` | `"separate"` | デザイン | 対象 | `separate`／`center` | ― | |
| `striped_train_fill`（列車欄の交互背景色の適用先） | `str` | `"both"` | デザイン | 対象 | `none`／`both`／`metadata`／`minute`。`is_striped_train_fill_for_metadata`／`_for_minute`で適用先を判定 | ― | **旧資料は`bool`／`True`（誤り）**。旧bool値は読み込み時に文字列へ正規化される |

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
| `title_fill`（タイトルの背景色） | `str \| None` | `None` | デザイン | 対象 | | 5章参照 | `None`は塗りなし（確定）。Webのみ、CSSの黒背景をやめる変更が必要 |
| `title_font_color`（タイトルの文字色） | `str` | `"000000"` | デザイン | 対象 | | ― | |
| `title_font_name`（タイトルのフォント） | `str` | `"源ノ角ゴシック JP"` | デザイン | 対象 | | ― | |
| `title_font_size`（タイトルの文字サイズ） | `int` | `14` | デザイン | 対象 | | ― | ダイアログは6〜72。保存・復元では範囲検証なし |

### 3.5 ヘッダー設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `up_header_text`（上りヘッダー文字列） | `str` | `"上り"` | デザイン | 対象 | | ― | |
| `down_header_text`（下りヘッダー文字列） | `str` | `"下り"` | デザイン | 対象 | | ― | |
| `header_fill`（ヘッダーの背景色・共通） | `str \| None` | `None` | デザイン | 対象 | 方向別色が未設定のとき使用 | 5章参照 | 方向別→共通→`D9EAD3`の順で補う（確定）。Excelを塗りなしから`D9EAD3`に変更 |
| `up_header_fill`（上りヘッダーの背景色） | `str \| None` | `None` | デザイン | 対象 | 設定されていれば`header_fill`より優先 | 5章参照 | **旧資料に記載なし（追加）** |
| `down_header_fill`（下りヘッダーの背景色） | `str \| None` | `None` | デザイン | 対象 | 同上 | 5章参照 | **旧資料に記載なし（追加）** |
| `header_font_color`（ヘッダーの文字色） | `str` | `"FAFAFA"` | デザイン | 対象 | | ― | 背景が塗りなしだとコントラストが低い可能性（未確認） |
| `header_font_name`（ヘッダーのフォント） | `str` | `"源ノ角ゴシック JP Heavy"` | デザイン | 対象 | | ― | |
| `header_font_size`（ヘッダーの文字サイズ） | `int` | `12` | デザイン | 対象 | | ― | |

### 3.6 時刻表本体の設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `timetable_fill`（時刻表の基本背景色・共通） | `str` | `"FAFAFA"` | デザイン | 対象 | 上り背景のフォールバック（`get_up_timetable_fill`） | ― | 旧共通値。ダイアログに入力欄なし。Webに入力経路なし |
| `timetable_alt_fill`（時刻表の交互背景色・共通） | `str` | `"C8E6C9"` | デザイン | 対象 | 同上 | ― | 同上 |
| `up_timetable_fill`（上り基本背景色） | `str` | `"FAFAFA"` | デザイン | 対象 | 既定値と異なるときのみ専用値が優先 | ― | **旧資料に記載なし（追加）**。既定値と同値の指定は共通値と区別できない |
| `up_timetable_alt_fill`（上り交互背景色） | `str` | `"C8E6C9"` | デザイン | 対象 | 同上 | ― | **旧資料に記載なし（追加）** |
| `down_timetable_fill`（下り基本背景色） | `str` | `"FAFAFA"` | デザイン | 対象 | `get_entry_fill`が直接参照（共通値にはフォールバックしない） | ― | **旧資料に記載なし（追加）**。上りと下りで非対称 |
| `down_timetable_alt_fill`（下り交互背景色） | `str` | `"C8E6C9"` | デザイン | 対象 | 同上 | ― | **旧資料に記載なし（追加）** |
| `timetable_border_color`（時刻表の標準罫線色） | `str` | `"FAFAFA"` | デザイン（用途未確認） | 対象 | | ― | ダイアログ・プレビュー・Excel・Webの調査対象コードから参照が見つかっていない（リポジトリ全体での使用有無は未確認）。削除せず保持する |
| `timetable_border_width`（時刻表の標準罫線幅） | `str` | `"thin"` | デザイン（用途未確認） | 対象 | | ― | 同上 |

### 3.7 時刻欄の設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `hour_fill`（時刻欄の背景色） | `str \| None` | `None` | デザイン | 対象 | | 5章参照 | 時刻表本体の背景色で補う（確定）。WebはCSSの黒背景を除去。別配置は方向別・交互色、中央配置は共通背景色（共通背景色設定が有効ならその色、無効なら`TimetableDisplayConfig.timetable_fill`）を使う |
| `hour_font_color`（時刻欄の文字色） | `str` | `"000000"` | デザイン | 対象 | | ― | |
| `hour_font_name`（時刻欄のフォント） | `str` | `"源ノ角ゴシック JP Heavy"` | デザイン | 対象 | | ― | |
| `hour_font_size`（時刻欄の文字サイズ） | `int` | `10` | デザイン | 対象 | | ― | |

### 3.8 列車欄の設定

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `train_fill`（列車欄の背景色） | `str \| None` | `None` | デザイン | 対象 | `striped_train_fill`の適用先と組み合わせて`get_entry_fill`が決定。`None`なら方向別基本色 | 5章参照 | Webは色＋有効フラグ（`train_fill_enabled`）で表現 |
| `train_font_color`（列車欄の基本文字色） | `str` | `"000000"` | デザイン | 対象 | 個別フォント色のフォールバック先 | ― | |
| `train_column_width`（列車欄の幅） | `float` | `7.0` | デザイン | 対象 | | ― | **旧資料に記載なし（追加）**。ダイアログ・Webとも1〜50（0.5刻み） |
| `train_upper_row_height`（列車欄の上段の高さ） | `float` | `18.0` | デザイン | 対象 | | ― | **旧資料に記載なし（追加）**。1〜100（0.5刻み） |
| `train_lower_row_height`（列車欄の下段の高さ） | `float` | `20.0` | デザイン | 対象 | | ― | **旧資料に記載なし（追加）**。1〜100（0.5刻み） |
| `minute_font_color`（分の文字色） | `str \| None` | `None` | デザイン | 対象 | 未設定（`None`または空）なら`minute_color_mode`で決定（3.11の決定順） | 5章参照 | 種別色がある種別は種別色が優先 |
| `use_train_type_short_name`（列車種別の略称使用） | `bool` | `False` | デザイン | 対象 | 略称の存在は路線の種別データに依存 | ― | 表示方式の設定だが、適用結果はダイヤ依存。略称データ自体はプリセットに含まれないため、デザイン設定としてプリセット対象とする（確定）。コード上も表示設定として扱われている |
| `show_destination`（行先の表示有無） | `bool` | `True` | デザイン | 対象 | | ― | |
| `show_destination_legend`（行先凡例の表示有無） | `bool` | `True` | デザイン | 対象 | 方向別の表示項目（3.10）にも依存 | ― | 駅略称・無印の行先凡例を制御。ダイアログの入力欄は「駅略称の行先凡例を表示する」。凡例の対象は選択した時刻表に現れる行先 |

### 3.9 列車欄のフォント設定

`*_font_mode` は、他項目のフォント設定を参照する方式を選ぶ。参照先と解決順は4.2を参照。

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `metadata_font_name`（行先・列車種別の基本フォント） | `str` | `"源ノ角ゴシック JP"` | デザイン | 対象 | `destination_*`／`train_type_*`が`None`のときのフォールバック先 | ― | Webの独自初期値は廃止予定 |
| `metadata_font_size`（行先・列車種別の基本文字サイズ） | `int` | `6` | デザイン | 対象 | 同上 | ― | Webの独自初期値は`9`（廃止予定） |
| `minute_font_name`（分のフォント） | `str` | `"源ノ角ゴシック JP"` | デザイン | 対象 | | ― | |
| `minute_font_size`（分の文字サイズ） | `int` | `10` | デザイン | 対象 | | ― | Webの独自初期値は`9`（廃止予定） |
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
| `show_legend`（凡例の表示有無） | `bool` | `True` | デザイン | 対象 | | ― | **旧資料に記載なし（追加）**。ダイアログに入力欄なし。プレビュー・Excel・Webで参照 |
| `show_train_type_legend`（列車種別凡例の表示有無） | `bool` | `True` | デザイン | 対象 | | ― | **旧資料に記載なし（追加）**。同上 |
| `show_up_destination_legend`（上り行先凡例の表示有無） | `bool` | `True` | デザイン | 対象 | `show_destination_legend`と併せて判定 | ― | **旧資料に記載なし（追加）**。同上 |
| `show_down_destination_legend`（下り行先凡例の表示有無） | `bool` | `True` | デザイン | 対象 | 同上 | ― | **旧資料に記載なし（追加）**。同上 |
| `legend_label_fill`（凡例ラベルの背景色） | `str` | `"000000"` | デザイン | 対象 | | ― | |
| `legend_fill`（凡例本体の背景色） | `str` | `"FAFAFA"` | デザイン | 対象 | | ― | |
| `legend_font_color`（凡例本体の文字色） | `str` | `"000000"` | デザイン | 対象 | | ― | |
| `legend_label_font_name`（凡例ラベルのフォント） | `str` | `"源ノ角ゴシック JP Heavy"` | デザイン | 対象 | | ― | |
| `legend_font_name`（凡例本体のフォント） | `str` | `"源ノ角ゴシック JP"` | デザイン | 対象 | | ― | |
| `legend_label_font_size`（凡例ラベルの文字サイズ） | `int` | `8` | デザイン | 対象 | | ― | |
| `legend_font_size`（凡例本体の文字サイズ） | `int` | `8` | デザイン | 対象 | | ― | |
| `legend_label_font_color`（凡例ラベルの文字色） | `str` | `"FAFAFA"` | デザイン | 対象 | | ― | |
| `legend_row_height`（凡例の行の高さ） | `float` | `24.2` | デザイン | 対象 | | ― | ダイアログは10.0〜100.0（0.1刻み） |

### 3.11 新規追加項目（現行の`TimetableDisplayConfig`には存在しない）

Web版にのみ存在する項目のうち、共通設定に取り込むのは`minute_color_mode`の1項目のみ（手順2で確定）。モデルと解決ロジックは**実装済み**（コミット済み）。Web版のフォーム・描画は未対応（実装段階3）。

| フィールド名（日本語名称） | 型 | デフォルト | 分類 | プリセット | 参照・依存 | `None`の意味 | 備考 |
|---|---|---|---|---|---|---|---|
| `minute_color_mode`（分の文字色の決定方法） | `str`（`legend`／`custom`） | `"custom"` | デザイン | 対象 | 下記の決定順を参照 | ― | 既存76フィールドの末尾に追加。既定`"custom"`はWindowsの既存挙動（`minute_font_color=None`なら`train_font_color`）と同じ |

分の文字色の決定順（確定）：

1. `minute_font_color`が明示されていれば、その色（`None`のまま共通モデルで保持し、実色に潰さない）。
2. `train_type_colors`に色がある種別は、その種別色（`get_entry_font_settings`が上書き）。
3. 上記以外は、`legend`なら凡例の共通文字色（`legend_font_color`）、`custom`なら`train_font_color`。

解決ロジックは共通の`get_entry_font_settings`に置く。Webのフォーム操作中のJSプレビューも同じ規則に合わせる。

#### 共通設定に取り込まない項目

| Web項目 | 理由 |
|---|---|
| `train_fill_enabled` | フォーム上の表現。`False`のとき`train_fill`は`None`、`True`のとき色。共通設定では「色または`None`」で表す。無効化後も色欄に前の色を残す動作は、フォームの一時状態として扱う |
| `show_station_legend` | Windowsの`show_destination_legend`（ダイアログの入力欄「駅略称の行先凡例を表示する」）が、同じ機能（駅略称・無印の凡例）を担っているため。Web側は設定値と凡例文字列を作るが、描画もフォームの入力欄もなく、保存のたびに`False`になる。Step4 P2.3でWeb側のコードを除去し、既存JSONのキーは未使用項目として無視する |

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
  - `minute_*` → `minute_font_name`、`minute_font_size`、`minute_font_color`。分色が未設定（`None`または空）なら`minute_color_mode`で決める（`legend`なら`legend_font_color`、`custom`なら`train_font_color`。3.11の決定順）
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

差分調査（基準コミット `d5bcbc5`）に基づく修正。

| 内容 | 変更 |
|---|---|
| 列車種別ごとの設定 | 4項目→6項目（分強調2項目を追加） |
| `train_type_visible`の日本語名称 | 「表示有無」→「凡例表示」 |
| `striped_train_fill` | `bool`／`True`→`str`／`"both"`（4値） |
| 追加したフィールド | 方向別ヘッダー色2、方向別時刻表色4、列車欄の寸法3、凡例表示4（計13）と分強調2（計15項目） |
| メソッド | 3件→7件 |
| 備考の追加 | `timetable_border_*`は用途未確認（調査対象コードから参照なし）、`timetable_fill`系は旧共通値 |
| 新規追加 | `minute_color_mode`のみを3.11に記載。`show_station_legend`、`train_fill_enabled`は取り込まない |
| 分類の確定 | `use_train_type_short_name`を「デザイン／プリセット対象」に確定 |

## 5. `None`の描画仕様

**基準はWindowsプレビュー**とする（確定）。ExcelとWebプレビューを、Windowsプレビューの現行処理に揃える。
`None`のときの具体的な色は、実装後に目視で確認し、必要なら色コードを修正する。

### 5.1 項目別仕様

| 項目 | `None`のときの採用値 | Excel | Webプレビュー |
|---|---|---|---|
| `title_fill` | 塗りなし（白を指定したものとして扱わない） | 変更なし（塗りなし） | CSSの黒背景をやめる |
| `header_fill`、`up_header_fill`、`down_header_fill` | 方向別 → 共通 → `D9EAD3` の順で補う | 塗りなし → `D9EAD3`に変更 | 変更なし（CSSの`#d9ead3`） |
| `hour_fill` | 時刻表本体の背景色（Windowsの現行処理に従う） | Windowsの現行処理に揃える | CSSの黒背景を除去。別配置は上り/下りの方向別基本色・交互色を使い、中央配置は共通背景色（共通背景色設定が有効ならその色、無効なら`TimetableDisplayConfig.timetable_fill`）を使う。中央配置では方向別色・交互色を使わない |
| `train_fill` | 単一のフォールバック色にしない。Windowsの`get_entry_fill`の優先順位・条件分岐に従う（交互背景、種別色、分強調、方向別の時刻表背景色が関係）。**ただし`striped_train_fill`の適用先は、モード名の意味に従う（5.6）** | 変更なし（`minute`モードの分行の交互背景は現状が正しい） | 5.6に従う |
| `minute_font_color` | `minute_color_mode`により決定（確定済み。3.11参照） | 実装済み | 実装済み |
| `*_font_name`、`*_font_size`、`*_font_color`（行先・列車種別） | 5.2を参照 | 同左 | 同左 |
| 上り・下りの時刻表背景色 | `get_up_timetable_fill`などWindowsの現行処理に従う | 同左 | 同左 |

### 5.2 フォント項目

- `None`、空文字、`0`の扱いは、Windowsの現行処理（`get_entry_font_settings`、未設定ならフォールバック先を使う）に従う。
- Webの`metadata_font_size`の独自値`9`は廃止し、共通の既定値`6`を使う。
- ExcelとWebは、可能な限り共通の解決処理（`get_entry_font_settings`）を使う。

### 5.3 列車種別ごとの辞書

対象は`train_type_colors`、`train_type_fills`、`train_type_minute_highlight_fills`。

- 辞書が`None`、`{}`、該当キーなし、値が`None`のいずれでも、**取得できなければ通常の表示色・背景色（デフォルト値）を使う**。
- 例外処理の新設や、Windowsの現行挙動を変える変更は行わない。

### 5.4 凡例

- 列車種別凡例の項目の文字色は、種別色がなければ通常の列車文字色（デフォルト値）を使う。
- 凡例の背景色、ラベル背景色、文字色は、Windowsの現行処理に従う。

### 5.5 実装時の扱い

- 変更が必要な箇所は、上表の「Excel」「Webプレビュー」列で「変更」と書いた項目。実装段階3・4で行う。
- 色コードの確認と修正は、実装後に目視で行う。

### 5.6 `striped_train_fill`の適用先（Windowsプレビューの不具合を含む）

| `striped_train_fill` | 行先・種別の行 | 分の行 |
|---|---|---|
| `none` | 交互なし | 交互なし |
| `both` | 交互 | 交互 |
| `metadata` | 交互 | 交互なし |
| `minute` | 交互なし | 交互 |

- Excelの`minute`モードは、分の行のみが交互背景になり、上表と一致している（目視確認済み）。
- Windowsプレビューの`minute`モードは、分の行が交互背景にならず、行先・種別の行と同じ色になる。**不具合として、プレビューを修正する**（Excelは変更しない）。
- `metadata`モードのプレビューで、分の行も交互になっているとの目視報告がある。上表と異なる場合は、同じく不具合として扱う（コードで確認する）。

## 6. JSON保存・プリセットに関する確定事項

詳細な形式・検証ルールは、別資料「プリセットJSON v2 仕様」（手順4）で定める。ここでは確定事項のみを記す。

- プリセットは、ダイヤをまたぐ共通デザインとして使う。
- プリセット対象は、デザイン設定。駅略称・無印設定は含まない（`Preset.config`に含まれないことを確認済）。
- 3.1の6項目は、公式・ユーザーを問わずプリセット適用の対象外（現在値を保持）。プリセットファイルにも含めない。
- 用途未確認の項目（`timetable_border_*`など）を含め、`TimetableDisplayConfig`のうちプリセット対象の全項目を書き出す。
- プリセット形式は`version: 2`のみ。**v1からの移行は行わない**（v1は読み込み拒否）。
- 除外項目（6項目）の定義は、1か所の定数にまとめる（クラスは分割しない。フィールドの並び順は変えない）。
- 未知項目の保持、検証ルール、欠落時の補完は、手順4で決定する。
- ユーザープリセットの適用時の参照共有（`new_config = preset.config`の直接代入）は、修正対象。

## 7. 開発状況

| 項目 | 状態 |
|---|---|
| `TimetableDisplayConfig`のフィールド確認 | 完了（76フィールド） |
| 設定項目一覧の更新（手順1） | 本版で完了（レビュー待ち） |
| 公式プリセットの保持項目（6項目）のコメント・テスト整備 | 完了 |
| 共通設定モデルの仕様整理（手順2） | 完了（`minute_color_mode`のみ追加） |
| `None`の描画仕様の整理（手順3） | 仕様決定済み（実装は未着手） |
| プリセットJSON v2の仕様策定（手順4） | 未着手 |
| テスト方針の整理（手順5） | 未着手 |
| 京王電鉄風・JR東日本風デザインの具体値決定 | 未着手 |
| 公式プリセットJSONの確定 | 未着手 |

