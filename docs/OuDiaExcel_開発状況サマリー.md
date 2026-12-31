# OuDiaExcel 開発状況サマリー
最終更新：2026年12月29日

## 1. プロジェクト概要

OuDiaSecondの`.oud2`ファイルを読み込み、駅時刻表を生成してExcelに出力するアプリケーション。
Windowsデスクトップ版を基準に、同等の機能をWeb版へ移植している。

GitHub：
https://github.com/tsukiotorw/OudiaExcel

## 2. 技術構成

| 項目 | 技術 |
|---|---|
| 言語 | Python 3.13 |
| デスクトップUI | Tkinter |
| Webバックエンド | FastAPI |
| Webテンプレート | Jinja2 |
| フロントエンド | HTML / CSS / JavaScript（`index.html`内のインラインJS） |
| Excel出力 | openpyxl |
| テスト | pytest |
| バージョン管理 | GitHub |

Web版の主なファイル：
- `src/web/routes.py`
- `src/web/railway_store.py`（路線データとセッション内設定の一時管理）
- `src/web/templates/index.html`
- `src/web/static/css/style.css`

起動コマンド：
- `python -m src.ui.main_window`
- `python -m uvicorn src.web.main:app --reload`

## 3. アプリケーションの基本構成

OuDiaSecondファイル
→ Reader → Tokenizer → SectionBuilder → Parser
→ Domain Model
→ StationTimetableGenerator
→ StationTimetable
→ ExcelWriter

Windows版とWeb版で、共通のドメインモデル・アプリケーション層を使う。

## 4. 主なドメインモデル・設定モデル

- `Station`、`Railway`、`Train`、`TrainType`、`StopTime`、`TimetableEntry`、`StationTimetable`、`Direction`
- `TimetableDisplayConfig`：表示設定の共通モデル（77フィールド）。Windows版・Web版・Excel出力が共有する。
- `Preset`：プリセット（`id`、`name`、`base_preset_id`、`config`、`extra_config`）。

## 5. Windows版の実装状況

実装済み：
- `.oud2`読み込み、駅時刻表生成、駅選択・プレビュー、駅略称・無印設定（同名駅は連動）
- 表示設定ダイアログ、列車種別の色・表示設定、行先表示・凡例、罫線・フォント等
- Excel出力、PNG出力
- プリセット機能（7章）

## 6. Web版の実装状況

### 実装済み

- 列車情報の上下段レイアウト、時刻欄の位置（`hour_column_mode`）、列車欄の幅
- 表示設定UIの6タブ化、PNG出力（ブラウザ内で生成）
- フォント設定方式（`destination_font_mode`、`train_type_font_mode`、`minute_font_mode`）：入力欄、保存・復元、共通モデルへの反映、プレビュー、Excel出力まで移植済み
- `striped_train_fill`の適用先をWindows版・Excelの仕様に合わせた（P2.2a）
- `title_fill`と`hour_fill`のCSS黒背景の廃止、`hour_fill`の背景色の決定（P2.2b）
- 表示設定のデフォルト値を`TimetableDisplayConfig()`に統一（P2.3）。`None`を実色に置き換えない。`train_fill_enabled`と`train_fill`を分離（無効にしても保存済みの色を保持）。`minute_color_mode`の既定値は`"custom"`。`show_station_legend`関連コードは`src/`から除去（`tests/web/test_routes.py`に、旧設定を無視する回帰テストが残る）
- Excel出力：表示項目がないセルに背景色を設定しない（列車欄の交互背景を使わない設定のとき）

#### P2.4a：RailwayStoreの導入

- `RailwayStore`による路線データの一時管理
- TTL：最終アクセスから60分
- セッション所有確認による他セッションからのアクセス防止
- 登録数制限：全体50件、1セッションあたり5件
- 上限を超えた場合はLRU方式で古いエントリを整理
- `.oud2`ファイルのアップロード上限：10MiB（10,485,760バイト）
- TTLの経過時間管理には`time.monotonic()`を使用

#### P2.4b：設定データのRailwayStore統合

- サーバー側設定JSONを廃止し、各RailwayStoreエントリに設定を保持
- RailwayのTTL切れやLRU整理に伴い、関連する設定も同時に破棄
- 同一セッション・同一内容の有効な再アップロードでは、既存エントリと設定を再利用し、TTLを延長
- 異なるセッション・異なるファイル間では設定を共有しない
- 設定の読み書きではコピーを使用し、意図しない内部データの変更を防止

#### Cookieの`secure`属性

- 環境変数`OUDIAEXCEL_COOKIE_SECURE`で制御
- 未設定時の既定値は`false`
- `true`または`false`を指定可能（大文字・小文字を区別しない）
- それ以外の値は設定エラーとする
- 本番環境ではHTTPS利用を前提に`true`を設定する

### プレビューへの反映タイミング

即時反映（JS）：
- タイトル、ヘッダー、時刻欄の、フォント・色・背景色・罫線
- 列車欄の、各フォント（名前・サイズ・色）と`*_font_mode`、`minute_color_mode`、`train_font_color`、`train_fill_enabled`、`train_fill`、`striped_train_fill`、方向別の基本色・交互色、列車種別の略称、種別の色・背景色・分強調色
- 凡例の、表示・フォント・色・背景・高さ・罫線、種別ごとの凡例表示

保存後に反映（サーバー往復が必要）：
- `show_destination`、`train_type_column_visible_{index}`
- `destination_position`、`train_type_position`、`metadata_order`、`train_upper_row_height`、`train_lower_row_height`
- `hour_column_mode`、`train_column_width`
- 駅略称・無印設定（同名駅の入力欄を同期するJSはあるが、プレビューの描画更新はない）

#### P2.5：プリセット機能

- ダウンロード（`POST /presets/download`）：画面の現在値を、保存せずに`<プリセット名>.json`として出力する。解析処理は保存と共通（`_build_settings_from_form()`）
- アップロードと適用（`POST /presets/upload`）：検証して適用し、保存する。複数件は一覧から1件を選ぶ。駅略称・無印と列車種別の設定は、画面の現在値を保持する。エラー時は保存内容を変えない（未保存の入力は失われる）
- デザインの復元：デザイン設定の変更を`localStorage`にプリセットJSON v2で自動記録する。復元対象は、路線を読み込み直した時点の記録。ブラウザごとに1件で、複数タブでは最後の変更が残る
- 設定の逆変換は`_display_settings_from_config()`。列の幅と行の高さは、入力欄の刻みに丸める

### 未実装

- 公式プリセットの選択UI（公式プリセットの中身が空のため）

## 7. 共通設定モデルとプリセット（Step4）

### 共通設定モデル

- `minute_color_mode`（`legend`／`custom`、既定`"custom"`）を追加済み。分の文字色の決定順は、種別色、`minute_font_color`（空文字は未設定）、モード別（`legend`は`legend_font_color`、`custom`は`train_font_color`）。
- `train_fill_enabled`、`show_station_legend`は共通設定に取り込まない。後者はWindowsの`show_destination_legend`と機能が重複する。
- `use_train_type_short_name`はデザイン設定として、プリセット対象。

### プリセットJSON v2（Windows版・Web版で実装済み）

- `version: 2`のみ。v1は読み込み拒否。公式プリセットJSON（`keio.json`、`jr_east.json`）は`version: 2`で、中身は空（`presets: []`）。
- 列車種別インデックス依存の6項目（`train_type_colors`、`train_type_fills`、`train_type_visible`、`train_type_column_visible`、`train_type_minute_highlight_enabled`、`train_type_minute_highlight_fills`）は、プリセットに含めない。定義は`_TRAIN_TYPE_CONFIG_FIELDS`の1か所。読み込み時は無視し、適用時は現在値を保持する。
- 未知の項目は、`config`直下のものを`Preset.extra_config`に保持して書き戻す（表示設定には適用しない）。罫線の入れ子の未知キーは拒否。
- 検証は`src/application/preset_validation.py`（`CONFIG_FIELD_RULES`、`TYPE_ONLY_FIELDS`）。範囲・許可値・色・罫線・`version`を、不正なら拒否する。
- 適用は`apply_preset(current_config, preset)`（公式・ユーザー共通。独立したオブジェクトを返す）。`apply_official_preset`は互換のため残し、共通処理を呼ぶ。
- 駅略称・無印設定は、プリセットに含めない。

## 8. `None`の描画と`striped_train_fill`の仕様

仕様の正本は`docs/design/TimetableDisplayConfig_設定項目一覧.md`の5章。
- `title_fill=None`：塗りなし。
- `header_fill`、`up_header_fill`、`down_header_fill`：方向別、共通、`D9EAD3`（`DEFAULT_HEADER_FILL`）の順。Excelの中央時刻列ヘッダーは、共通、`D9EAD3`の順。
- `hour_fill=None`：時刻表本体の背景色。
- `striped_train_fill`の適用先（`none`：なし、`both`：行先・種別と分、`metadata`：行先・種別のみ、`minute`：分のみ）。Windowsプレビュー（P2.1b）、Excel（P2.1c）、Web（P2.2a）に反映済み。交互対象の行は、交互色が種別色・分強調色より優先される。

## 9. 関連ドキュメント（`docs/design/`）

- `TimetableDisplayConfig_設定項目一覧.md`：全フィールドの型・既定値・分類・プリセット対象・`None`の意味
- `プリセットJSON_v2仕様.md`：プリセットJSON v2の仕様（実装済み）
- `development_environment_guide.md`：AIツールの利用方針（§9）に、Copilotの利用が反映されていない。更新が必要

## 10. 今後の予定

| 区分 | 内容 |
|---|---|
| P2.4 | 完了：Webの設定JSON廃止、RailwayStoreへの設定統合、TTL・所有確認・アップロード上限、Cookieの`secure`環境変数制御 |
| P2.5 | 完了：Webのプリセット機能（ダウンロード／アップロード、`localStorage`によるデザイン復元） |
| P2.6 | 完了：Windowsの設定保存先の変更（10章の後の「Windows版の設定保存」を参照） |
| 周辺機能 | `base_preset_id`の運用（削除・名前変更・読み込みは実装済み。書き出しは未実装） |
| 公式プリセット | 京王電鉄風、JR東日本風の具体的な設定値（現在は空） |
| 小作業 | `.gitignore`への一時ディレクトリの追加、開発環境手順書の更新 |
| 低優先度 | `timetable_border_color`、`timetable_border_width`の用途の確認（現状、ダイアログ・プレビュー・Excel・Webから参照なし。削除せず保持） |

### Windows版の設定保存（P2.6）

- 保存先の既定は`ドキュメント\OuDiaExcel`。画面の「保存先」で変更できる。`%APPDATA%\OuDiaExcel\config.json`には、選んだパスだけを記録する
- 路線ごとに`<oud2名>.settings.json`（`version: 1`）を作り、駅略称・無印・表示設定を保存する。ファイル内の`.oud2`のパスで照合する
- 移動した`.oud2`は、引き継ぐか確認する。旧`station_aliases.json`は、開いた路線をコピーし、削除しない
- 保存先の変更では、設定ファイルをコピーする。同じ路線の記録は、変更先を優先する
- ユーザープリセットは、`.oud2`の隣のまま
- 保存先のフォルダにアクセスできない場合（外付けドライブの取り外しなど）の警告はない
- `.oudproj`は未着手

### Windows版のプリセットファイル操作

- 任意のJSONからの読み込み（一覧に追加）と、ユーザープリセットの上書き保存・名前変更・削除を実装済み

## 11. 既知の制約・課題

- Excel出力：同じセルに複数項目（行先と列車種別など）が入る場合、フォントは先頭項目のものがセル全体に使われる（共通の`ExcelWriter`の制約。リッチテキストで解消可能）。
- Web：Windowsにある、フォント設定方式の循環を防ぐ選択肢の動的制限がない（循環しても、独立設定にフォールバックするため表示は壊れない）。優先度は低い。
- 実機確認が必要：WebとWindowsの見た目の比較、Excelの罫線・書式の細部。
- 通常の保存は制御文字を拒否しないため、直接送信するとExcel出力が失敗する可能性がある。
- `save_presets()`は1MiBを確認しないため、大量に保存すると読み込めなくなる。
- プリセットのフォント名で、プレビューのCSSに値を混入できる可能性がある（未検証）。

## 12. 直近の開発状態

### テスト結果

- pytest：521 passed, 2 skipped（2026年12月29日、`pytest -s`）

### 直近の完了

- P2.1（Windows・Excelの`None`の描画）
- P2.2a、P2.2b、P2.3
- P2.4a、P2.4b
- Excel出力の空欄セル背景色の修正
- Web版Excel出力に`striped_train_fill`が反映されない不具合の修正
- P2.5（ブラウザでの手動確認済み）

### P2.4の動作確認状況

**手動動作確認済み**
- Web版の基本動作・ファイル読み込み
- 表示設定の保存・復元
- セッション間・ファイル間の設定分離
- Excel出力

**未確認（環境・サンプルファイルの制約）**
- 10MiBを超える実際の`.oud2`ファイルを使ったアップロード上限の確認。アップロード上限に関する自動テストは実施済み。
- Railway本番環境での`OUDIAEXCEL_COOKIE_SECURE=true`設定と、HTTPS通信時のCookie属性確認。本番環境が未構築のため未確認。環境変数の値の判定処理は自動テスト済み。

### 次の作業

- 公式プリセットの設定値（ユーザーが作成）と、Web版の公式プリセット選択UI
