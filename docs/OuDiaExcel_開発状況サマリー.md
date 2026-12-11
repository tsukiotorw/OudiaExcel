# OuDiaExcel 開発状況サマリー
最終更新：2026年12月11日

## 1. プロジェクト概要

OuDiaSecondの`.oud2`ファイルを読み込み、駅時刻表を生成してExcelに出力するアプリケーション。
Windowsデスクトップ版を開発した後、同等の機能をWeb版へ移植中。

GitHub：
https://github.com/tsukiotorw/OudiaExcel

## 2. 現在の技術構成

| 項目 | 技術 |
|---|---|
| 言語 | Python 3.13 |
| デスクトップUI | Tkinter |
| Webバックエンド | FastAPI |
| Webテンプレート | Jinja2 |
| フロントエンド | HTML / CSS / JavaScript |
| Excel出力 | openpyxl |
| テスト | pytest |
| バージョン管理 | GitHub |

Web版の主なファイル：
- `src/web/routes.py`
- `src/web/templates/index.html`
- `src/web/static/css/style.css`

起動コマンド：
`python -m uvicorn src.web.main:app --reload`

## 3. アプリケーションの基本構成

基本的なデータ処理の流れ：
OuDiaSecondファイル
→ Reader
→ Tokenizer
→ SectionBuilder
→ Parser
→ Domain Model
→ StationTimetableGenerator
→ StationTimetable
→ ExcelWriter

Windows版とWeb版で共通のドメインモデル・アプリケーション層を活用する方針。

## 4. 主なドメインモデル

- `Station`：駅情報。正式名称、略称、無印設定などを保持。
- `Railway`：路線情報。駅・ダイヤなどを保持。
- `Train`：列車情報。
- `TrainType`：列車種別。
- `StopTime`：停車時刻。
- `TimetableEntry`：駅時刻表の各列車情報。
- `StationTimetable`：駅時刻表。上下方向の情報を保持。
- `Direction`：上り・下りの方向を表す。

## 5. Windows版の実装状況

主な実装済み機能：

- `.oud2`ファイル読み込み
- 駅時刻表生成
- 駅選択・プレビュー表示
- 駅略称設定
- 同名駅の略称連動
- 無印設定
- 表示設定ダイアログ
- 列車種別の色・表示設定
- 行先表示・凡例
- 罫線・フォント等の表示設定
- Excel出力

Windows版はWeb版への機能移植元として扱う。


## 6. Web版の実装状況(追記・更新)

### 2026年12月時点の完了項目
- 列車情報の上下段レイアウト(`timetable_layout`、可変行数、行高、分罫線は分セルの上端)
- 時刻欄の位置(`hour_column_mode`:separate / center)。centerは共通CSS Gridで「上り・時刻欄・下り」。900px以下は各方向の左端に時刻欄を表示(Windows版との既知の差)
- 列車欄の幅(`train_column_width`、1〜50、0.5刻み、72×値÷7 px)。3構造(separate、center PC幅、center 900px以下)とExcel出力に反映
- 表示設定UIの6タブ化(駅設定・タイトル・ヘッダ・時刻欄・列車欄・凡例)、`active_tab` による保存後のタブ維持
- PNG出力:スクロールで隠れた部分を含めて出力(クローン展開方式)
- Excel出力:列車レイアウト設定(位置、順序、上段・下段の高さ)の反映漏れを修正

### 保存後反映の設定(JSの即時反映なし)
行先の表示、列車種別セルの表示、行先・種別の位置、表示順、上段・下段の高さ、時刻欄の位置、列車欄の幅

## 7. 次の作業(更新)
- フォント設定方式(`destination_font_mode`、`train_type_font_mode`、`minute_font_mode`)のWeb版への移植。Windows版にあるが、Webに入力欄・復元がなく、Excelは既定値のまま出力される
- Excel出力:Windows版との実出力の比較確認(罫線・書式の細部)
- 未使用の可能性がある `timetable_border_color`、`timetable_border_width` の扱いの確認(優先度低)

## 9. 直近の開発状態
- pytest:251 passed, 2 skipped
- Web版のブラウザ表示:確認済み
- 次の作業:フォント設定方式の移植に向けた事前調査
