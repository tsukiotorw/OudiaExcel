# プリセットJSON v2 仕様

最終更新：2026年12月29日  
状態：仕様策定・Windows版・Web版実装済み

## 1. 目的と範囲

表示設定プリセットをJSONファイルとして保存・読み込みするための共通形式を定める。Windows版とWeb版で同じファイルを使う。

本仕様では、JSONファイルの構造、設定項目の検証、未知項目の保持、プリセットの適用方法を定める。

範囲外（別途決定）：
- 保存先フォルダ、ファイル名
- Webのブラウザ内保存、アップロード・ダウンロードUI
- `.oudproj`との関係
- `base_preset_id`を利用した派生プリセットの運用

## 2. 確定済みの前提

- 形式は`version: 2`のみ。v1からの移行は行わない（v1は読み込みを拒否する）。
- プリセットは、ダイヤをまたぐ共通デザインとして使う。駅略称・無印設定は含めない。
- 列車種別インデックス依存の6項目は、プリセットに**含めない**。適用時は現在値を保持する。
- 上記6項目以外の`TimetableDisplayConfig`の項目は、用途未確認のものを含め、**すべて書き出す**。
- 除外する6項目の名前は、**1か所の定数**で定義する。
- 未知項目の保持はファイル層で行う。検証ルールは共通層に置く。
- 公式プリセットとユーザープリセットは、同じ適用処理を使用する。

### 除外する6項目

- `train_type_colors`
- `train_type_fills`
- `train_type_visible`
- `train_type_column_visible`
- `train_type_minute_highlight_enabled`
- `train_type_minute_highlight_fills`

## 3. ファイル構造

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

- トップレベルのキーは`version`と`presets`のみ。それ以外のキーがあれば拒否する。
- 各プリセットのキーは`id`、`name`、`base_preset_id`、`config`の4つのみ。過不足があれば拒否する。
- `id`と`name`は空でない文字列。ファイル内で重複を許さない。
- 説明・作者などのメタデータを追加する場合は、プリセットのキーが変わるため、別のバージョンで行う。

## 4. `config`の仕様

### 4.1 書き出し

- 除外する6項目を除く、`TimetableDisplayConfig`の全項目を明示的に書き出す。
- 項目の順序は、`TimetableDisplayConfig`のフィールド順とする。
- `None`はJSONの`null`で書き出す。
- 入れ子の罫線（`BorderConfig`、`BorderSideConfig`）は、辞書として書き出す。
- `str | None`の色項目について、空文字`""`は`null`に正規化して書き出す。
- 色コードは大文字に統一して書き出す。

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
- 数値の範囲は、Webの現行検証を基準とする。範囲のみ検証し、0.5刻みなどの刻みは検証しない。
  - フォントサイズ：6〜72
  - `train_column_width`：1〜50
  - `train_upper_row_height`、`train_lower_row_height`：1〜100
  - `legend_row_height`：10〜100
- 色：6桁の16進文字列（大文字小文字は区別しない。保存時は大文字）。`None`を許す項目は`null`も可。
- 選択肢の項目（`destination_position`、`metadata_order`、`hour_column_mode`、`striped_train_fill`、`*_font_mode`、`minute_color_mode`、罫線の`style`など）：許可値以外は拒否する。
- フォントモードは項目ごとに許可値のみを検証し、相互参照の循環は拒否しない。`get_entry_font_settings`が独立設定に戻して解決する。
- 同じ検証ルールを、読み込み時と保存時の両方で使う。

### 4.4 検証ルールの詳細

**ファイル全体**

- 1件でも不正があれば、ファイル全体を拒否する。
- `version`は整数型で、値が2のときだけ許可する（`true`などは拒否）。

**数値**

- `int`項目：整数のみ。`bool`は拒否。
- `float`項目：整数または小数。`bool`は拒否。
- `None`が正規値の項目（`destination_font_size`など）は、範囲検証より先に`null`を許可する。
- 数値は有限であること（`NaN`、`Infinity`、`1e999`のような桁あふれを拒否する）。範囲は4.3のとおり。

**色（罫線の色を含む）**

- 6桁の16進文字列。`#`付きは拒否。
- 読み込み時は大文字小文字を区別せず、保存時は大文字に統一する。
- `str | None`の色項目は`null`を許可する。
- 空文字`""`は拒否する。ただし保存時は、`str | None`の色項目の`""`を`null`に正規化してから書き出す（`minute_font_color`を含む）。

**罫線（`BorderConfig`、`BorderSideConfig`）**

- 各辺（`top`、`bottom`、`left`、`right`）と、辺の内部（`enabled`、`color`、`style`）の欠落は、既定値で補う。
- 型や値が不正なら拒否する。
- 入れ子の未知キーは拒否する。

**未知項目の保持**

- `config`直下の未知項目だけを保持する。
- 入れ子（罫線の内部）は対象外。
- 未知項目は表示設定への適用対象とせず、保存時に書き戻す。

**使用できない文字**

- `config`の既知の文字列項目、`id`、`name`、`base_preset_id`では、制御文字、サロゲート、`U+FFFE`、`U+FFFF`を拒否する。
- 未知項目は、キーと値のサロゲートだけを拒否する。

**サイズと深さ**

- 読み込むファイルは1MiB以下とする。
- JSONのネストは20階層を上限とする。
- 保存時はサイズを確認しない。

**`base_preset_id`**

- `null`、または空でない文字列。
- 参照先の存在は検証しない。
- 派生プリセットとしての動作は、今回は実装しない。

## 5. 適用

- 公式プリセット、ユーザープリセットとも、同じ規則で適用する。
- 除外する6項目は、現在値を保持する。
- それ以外の項目は、プリセットの値で置き換える。
- 適用後の設定は、プリセット本体と**別のオブジェクト**とする（参照を共有しない）。
- 適用後の編集がプリセットに影響しないこと。
- 元のプリセットは変更しない。

## 6. 未決・将来の拡張

- プリセットの保存先、ファイル名。
- 説明・作者などのメタデータ（追加する場合は新しいバージョンにする）。
- `base_preset_id`の運用（現状のUIは常に`null`で保存）。
- 公式プリセットの具体的なデザイン値（現在の公式JSONは空）。
- 公式プリセットのファイル配置（現在は`src/timetable/presets/official/`）。

## 7. 実装状況・現行コードの確認結果

### 7.1 実装済みの構成

| 対象 | 実装内容 |
|---|---|
| 共通検証 | `src/application/preset_validation.py`に検証ルールを集約 |
| 検証定義 | `CONFIG_FIELD_RULES`、`TYPE_ONLY_FIELDS`などで項目ごとの型・範囲・許可値を定義 |
| JSON読み書き | `preset_settings.py`でJSON v2の読み込み・保存を実装 |
| 未知項目の保持 | `Preset.extra_config`に`config`直下の未知項目を保持 |
| 除外項目 | `_TRAIN_TYPE_CONFIG_FIELDS`で6項目を一元管理 |
| プリセット適用 | `apply_preset(current_config, preset)`で公式・ユーザー共通の適用処理を実装 |
| 公式プリセット | `apply_official_preset`は互換性のため残し、共通処理を呼び出す |

### 7.2 JSON v2の実装状況

- バージョンは`version: 2`のみ対応。v1は読み込み拒否。
- 公式プリセットJSON（`keio.json`、`jr_east.json`）は`version: 2`。
- 現在の公式プリセットJSONは、どちらも`presets: []`であり、具体的なデザイン設定は未登録。
- 除外する6項目は、保存時に出力せず、読み込み時も無視する。
- 除外する6項目は、適用時に現在値を保持する。
- `config`直下の未知項目は`Preset.extra_config`に保持し、保存時に書き戻す。
- 罫線の入れ子にある未知キーは拒否する。
- 欠落した設定項目は`TimetableDisplayConfig()`の既定値で補う。
- 読み込み時と保存時に共通の検証ルールを適用する。
- 色コードは保存時に大文字に統一する。
- `str | None`の色項目の空文字は、保存時に`null`へ正規化する。
- ユーザープリセットと公式プリセットの適用処理は共通化済み。
- 適用時は除外6項目を現在値から引き継ぎ、独立した設定オブジェクトを生成する。

### 7.3 検証の定義

以下の値を共通検証ルールとして使用する。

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

### 7.4 未知項目の保持

- `Preset`に`extra_config`を追加し、未知項目を保持する。
- `extra_config`の既定値は空の辞書とする。
- 読み込み時は、既知項目と除外6項目を除いた`config`直下の項目を保持する。
- 保存時は、既知項目の後ろに未知項目を書き戻す。
- 未知項目は表示設定には適用しない。

## 8. 実装計画と進捗

JSON v2のWindows版実装計画P1〜P6は完了している。

| 段階 | 内容 | 状態 |
|---|---|---|
| P1 | 共通の検証定義（定数と、不正値を拒否する検証関数）を新設 | 完了 |
| P2 | `version`を2に変更。公式JSONをv2に更新し、v1を拒否 | 完了 |
| P3 | 除外6項目を保存時に出力せず、読み込み時に無視 | 完了 |
| P4 | 未知項目の保持 | 完了 |
| P5 | 型検証に範囲・許可値の検証を統合 | 完了 |
| P6 | ユーザープリセットの適用を公式と同じ規則に統一 | 完了 |
| P7以降 | Web版のプリセット機能への対応 | 完了 |

### P7以降のWeb版対応

- 検証・読み込み・適用は共通層を使う（`load_presets_json()`、`presets_to_json()`、`apply_preset()`）。
- ダウンロードは1件で、ファイル名は`<プリセット名>.json`。
- アップロードは、複数件のファイルから1件を選んで適用できる。
- ダウンロードと自動記録は現在の設定から新しいプリセットを作るため、読み込んだファイルの未知項目は引き継がない。
- 列の幅と行の高さは0.5刻み、凡例の行の高さは0.1刻みに丸めて適用する。
- `localStorage`の復元対象は、プリセット対象のデザイン設定のみとする。全設定の復元は、将来のプロジェクト機能で扱う。
- サーバー側の設定保存期間は、RailwayStoreのライフサイクルに従う。JSON v2の仕様とは分離して扱う。
