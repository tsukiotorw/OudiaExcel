# プリセットJSON v2 仕様（案）

最終更新：2026年12月16日
状態：現行コードの確認（7章）を反映した確定版（実装は未着手）。

## 1. 目的と範囲

表示設定プリセットをJSONファイルとして保存・読み込みするための共通形式を定める。Windows版とWeb版で同じファイルを使う。

範囲外（別途決定）：保存先フォルダ、ファイル名、Webのブラウザ内保存、`.oudproj`との関係。

## 2. 確定済みの前提

- 形式は`version: 2`のみ。v1からの移行は行わない（v1は読み込みを拒否する）。
- プリセットは、ダイヤをまたぐ共通デザインとして使う。駅略称・無印設定は含めない。
- 列車種別インデックス依存の6項目は、プリセットに**含めない**。適用時は現在値を保持する。
- 上記6項目以外の`TimetableDisplayConfig`の項目は、用途未確認のものを含め、**すべて書き出す**。
- 除外する6項目の名前は、**1か所の定数**で定義する。クラスは分割しない。
- 未知項目の保持はファイル層で行う。検証ルールは共通層に置く。

### 除外する6項目

`train_type_colors`、`train_type_fills`、`train_type_visible`、`train_type_column_visible`、`train_type_minute_highlight_enabled`、`train_type_minute_highlight_fills`

## 3. ファイル構造（案）

```json
{
  "version": 2,
  "presets": [
    {
      "id": "string",
      "name": "string",
      "base_preset_id": "string | null",
      "config": { "...": "..." }
    }
  ]
}
```

- トップレベルのキーは`version`と`presets`のみ。それ以外のキーがあれば拒否する（v1と同じ）。
- 各プリセットのキーは`id`、`name`、`base_preset_id`、`config`の4つのみ。過不足があれば拒否する（v1と同じ）。
- `id`と`name`は空でない文字列。ファイル内で重複を許さない（v1と同じ）。
- 説明・作者などのメタデータを追加する場合は、プリセットのキーが変わるため、別のバージョンで行う（今回は追加しない）。

## 4. `config`の仕様（案）

### 4.1 書き出し
- 除外する6項目を除く、`TimetableDisplayConfig`の**全項目**を明示的に書き出す。
- 項目の順序は、`TimetableDisplayConfig`のフィールド順とする。
- `None`はJSONの`null`で書き出す。
- 入れ子の罫線（`BorderConfig`、`BorderSideConfig`）は、辞書として書き出す。

### 4.2 読み込み
| ケース | 扱い |
|---|---|
| 項目が欠落している | 共通の既定値（`TimetableDisplayConfig()`）で補う |
| 未知の項目がある | 読み込み時に保持し、保存時にそのまま書き戻す。適用では使わない |
| 除外する6項目が書かれている | 無視する。保持も書き戻しもしない |
| 型が不正 | 読み込みを拒否する |
| 値が範囲外・許可値以外 | 読み込みを拒否する（4.3） |
| `version`が2以外（v1を含む） | 読み込みを拒否する |
| JSON構文が不正、`NaN`／`Infinity` | 読み込みを拒否する |

### 4.3 検証ルール（共通層）
- 型：項目ごとの型（`str`、`int`、`float`、`bool`、`str | None`など）と一致すること。`bool`は`int`として受け付けない。
- 数値の範囲は、Webの現行検証を基準とする。範囲のみ検証し、0.5刻みなどの刻みは検証しない（刻みは画面入力の都合のため）。
  - フォントサイズ：6〜72
  - `train_column_width`：1〜50
  - `train_upper_row_height`、`train_lower_row_height`：1〜100
  - `legend_row_height`：10〜100
- 色：6桁の16進文字列（大文字小文字は区別しない。保存時は大文字）。`None`を許す項目は`null`も可。
- 選択肢の項目（`destination_position`、`metadata_order`、`hour_column_mode`、`striped_train_fill`、`*_font_mode`、`minute_color_mode`、罫線の`style`など）：許可値以外は拒否する。許可値は現行コードの定義に合わせる（7.2）。フォントモード（`*_font_mode`）は項目ごとに許可値のみを検証し、相互参照の循環は拒否しない（`get_entry_font_settings`が独立設定に戻して解決する）。
- 同じ検証ルールを、読み込み時と保存時の両方で使う。

### 4.4 検証ルールの詳細（確定）

**ファイル全体**
- 1件でも不正があれば、ファイル全体を拒否する（v1と同じ）。
- `version`は整数型で、値が2のときだけ許可する（`true`などは拒否）。

**数値**
- `int`項目：整数のみ。`bool`は拒否。
- `float`項目：整数または小数。`bool`は拒否。
- `None`が正規値の項目（`destination_font_size`など）は、範囲検証より先に`null`を許可する。
- 数値は有限であること（`NaN`、`Infinity`、`1e999`のような桁あふれを拒否する）。範囲は4.3のとおり。

**色**（罫線の色を含む）
- 6桁の16進文字列。`#`付きは拒否。読み込み時は大文字小文字を区別せず、保存時は大文字に統一する。
- `str | None`の色項目は`null`を許可する。
- 空文字`""`は拒否する。保存時は、`str | None`の色項目の`""`を`null`に正規化してから書き出す（`minute_font_color`を含む。現行の保存処理が`""`を書き出すかは、実装時に確認する）。

**罫線（`BorderConfig`、`BorderSideConfig`）**
- 各辺（`top`、`bottom`、`left`、`right`）と、辺の内部（`enabled`、`color`、`style`）の欠落は、既定値で補う。
- 型や値が不正なら拒否する。入れ子の未知キーも拒否する。

**未知項目の保持**
- `config`直下の未知項目だけを保持する。入れ子（罫線の内部）は対象外。

**`base_preset_id`**
- `null`、または空でない文字列。参照先の存在は検証しない。派生プリセットとしての動作は、今回は実装しない。

## 5. 適用（案）

- 公式プリセット、ユーザープリセットとも、同じ規則で適用する。
- 除外する6項目は、現在値を保持する。
- それ以外の項目は、プリセットの値で置き換える。
- 適用後の設定は、プリセット本体と**別のオブジェクト**とする（参照を共有しない）。適用後の編集が、プリセットに影響しないこと。
- 元のプリセットは変更しない。

## 6. 未決・将来の拡張

- プリセットの保存先、ファイル名。
- 説明・作者などのメタデータ（追加する場合は新しいバージョンにする）。
- `base_preset_id`の運用（現状のUIは常に`null`で保存）。
- 公式プリセットのファイル配置（現在は`src/timetable/presets/official/`）。

## 7. 現行コードの確認結果

### 7.1 現状（確認済）

- バージョン定数は`_FILE_VERSION = 1`（`preset_settings.py:25`）。読み込みの比較（同:247）と保存出力（同:451）で使われている。
- `Preset`は`id`、`name`、`base_preset_id`、`config`のデータクラス。未知項目を持つ欄はない。
- 読み込みで`config`の未知項目は捨てられ、保存でも失われる（`preset_settings.py:122`、`station_alias_settings.py:194`）。
- 型検証は`_validate_typed_value`（`preset_settings.py:61`）。`bool`を`int`として拒否する処理は既にある。範囲・許可値の検証はない。
- 除外6項目の定数は`_TRAIN_TYPE_CONFIG_FIELDS`（`preset_settings.py:32`）。現在の使用箇所は、読み込み時のキー整数化、公式適用時の現在値維持、保存時のキー文字列化。**現行の保存は6項目を除外していない。**
- ユーザープリセットの適用は`new_config = preset.config`の直接代入（`main_window.py:484`）。公式適用（`apply_official_preset`）は6項目を保持し、別インスタンスを作る。
- 公式プリセットJSON（`keio.json`、`jr_east.json`）は、どちらも`version: 1`、`presets: []`。
- Webの検証（`routes.py`）は分散しており、不正値を既定値に置き換える方式。プリセット読み込みからは呼ばれていない。

### 7.2 検証の定義（Webの現行値。共通層に新規に定義する）

| 項目 | 範囲・許可値 |
|---|---|
| フォントサイズ（`title_font_size`、`header_font_size`、`hour_font_size`、`metadata_font_size`、`minute_font_size`、`destination_font_size`、`train_type_font_size`、`legend_font_size`、`legend_label_font_size`） | 6〜72 |
| `train_column_width` | 1〜50 |
| `train_upper_row_height`、`train_lower_row_height` | 1〜100 |
| `legend_row_height` | 10〜100 |
| 色 | 6桁の16進（保存時は大文字） |
| 罫線の`style` | `thin`、`medium`、`thick`、`dashed`、`dotted`、`double` |
| `destination_position`、`train_type_position` | `top`、`bottom` |
| `metadata_order` | `destination_first`、`train_type_first` |
| `hour_column_mode` | `separate`、`center` |
| `striped_train_fill` | `none`、`both`、`metadata`、`minute` |
| `destination_font_mode` | `independent`、`train_type` |
| `train_type_font_mode` | `independent`、`destination` |
| `minute_font_mode` | `independent`、`destination`、`train_type` |
| `minute_color_mode` | `legend`、`custom` |

Windowsダイアログの選択肢は、上記と一致している（確認済）。

### 7.3 未知項目の保持（確定）

- `Preset`に、未知項目を保持する欄を追加する（既定は空の辞書。既存の`Preset(...)`の呼び出しは変更不要）。
- 読み込み時：`config`のうち、既知の項目と除外6項目を除いたものを、そこに保持する。
- 保存時：既知の項目の後ろに書き戻す。

## 8. 実装計画（小さな単位）

各段階で全テストを実行し、段階ごとにコミットする。

| 段階 | 内容 | 既存テストの変更 |
|---|---|---|
| P1 | 共通の検証定義（7.2の定数と、不正値を拒否する検証関数）を新設。テスト追加。Web・プリセットは変更しない | なし |
| P2 | `version`を2に変更。公式JSON2件を`version: 2`に更新。`version: 1`を拒否する。サンプルファイルを削除または作り直す | `version: 1`のリテラルの更新（要承認） |
| P3 | 除外6項目：保存で書き出さない、読み込みで無視 | 6項目の往復を確認するテストの更新（要承認） |
| P4 | 未知項目の保持（7.3） | 未知項目の無視を確認するテストの更新（要承認） |
| P5 | 型検証に、範囲・許可値の検証（P1）を組み込む。テスト追加 | なし |
| P6 | ユーザープリセットの適用を、公式と同じ規則（6項目は保持、別インスタンス）に統一 | ユーザー適用の全置換を前提にしたテストがあれば更新（要確認） |
| P7以降 | Windowsの保存先変更、Webの対応（`None`を潰さない、初期値の統一、サーバーJSON廃止など） | 別途 |
