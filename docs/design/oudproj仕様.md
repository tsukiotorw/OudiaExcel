# プロジェクトファイル（.oudproj）v1 仕様

最終更新：2026年12月31日
状態：設計（未実装）

## 1. 目的と範囲

時刻表の作成状態を保存し、Windows版とWeb版の両方で開けるようにする。
`.oud2`は内包せず、外部ファイルとして参照する。

範囲外：自動保存、クラウド保存、作品共有、プロジェクト内プリセットの操作画面。

## 2. ファイル構造

UTF-8のJSON。拡張子は`.oudproj`。

```json
{
  "version": 1,
  "oud2": { "file_name": "line.oud2", "relative_path": "data/line.oud2" },
  "stations": [
    { "name": "東京", "alias": "東", "no_mark": false }
  ],
  "design": { "base_preset_id": null, "config": {} },
  "train_types": [
    {
      "name": "普通",
      "occurrence": 1,
      "text_color": "000000",
      "fill": "FFFFFF",
      "legend_visible": true,
      "column_visible": true,
      "minute_highlight_enabled": false,
      "minute_highlight_fill": "FFFF00"
    }
  ],
  "presets": []
}
```

### 2.1 `oud2`

- `relative_path`は、`.oudproj`のあるフォルダからの相対パス。区切りは`/`とする。
- 絶対パスは保存しない。相対パスを作れない場合（Windowsで別ドライブ）は`null`とする。

### 2.2 `stations`

- 駅名で対応付ける。同名駅は設定を共有する（現行仕様）。
- 略称も無印指定もない駅は、書かなくてよい。

### 2.3 `design`

- `config`は、プリセットJSON v2の`config`と同じ形式・検証・未知項目の扱いとする。
- `base_preset_id`は、元にしたプリセットのID。ない場合は`null`。

### 2.4 `train_types`

- `name`（種別名）と`occurrence`（同じ名前の中で何番目か。1始まり）で対応付ける。
- 対応する内部の設定は次のとおり。指定のないキーは未設定とする。

| キー | `TimetableDisplayConfig` |
|---|---|
| `text_color` | `train_type_colors` |
| `fill` | `train_type_fills` |
| `legend_visible` | `train_type_visible` |
| `column_visible` | `train_type_column_visible` |
| `minute_highlight_enabled` | `train_type_minute_highlight_enabled` |
| `minute_highlight_fill` | `train_type_minute_highlight_fills` |

### 2.5 `presets`

- プリセットJSON v2の`presets`の要素と同じ形式。
- 画面で操作できるようになるまでは、読み込んだ内容をそのまま書き戻す。

## 3. 読み込みと検証

- `version`が1以外、JSONが不正、型や値が不正な場合は、全体を拒否する。
- 上限は1MiB、ネストは20階層。使用できない文字はプリセットと同じ。
- トップレベル、`stations`、`train_types`の未知のキーは、保持して書き戻す。
- `.oud2`にない駅や種別の設定は、適用せず保持する。

## 4. `.oud2`の探し方

- Windows版：`relative_path`、次に`.oudproj`と同じフォルダの`file_name`の順に探す。
  見つからなければ、利用者に選んでもらう。
- Web版：`.oudproj`と`.oud2`の両方を利用者が選ぶ。
- ファイル名が異なる`.oud2`を選んだ場合は、確認する。

## 5. 路線ごとの設定ファイルとの関係

- プロジェクトを開いていないときは、現在の動作を変えない。
- プロジェクトを開いている間は、設定の保存先をプロジェクトにし、
  路線ごとの設定ファイル（`<oud2名>.settings.json`）は変更しない。
- 保存は「保存」と「名前を付けて保存」で行う。書き込みは一時ファイル経由とする。
- 未保存の変更がある状態で閉じる場合や、別のファイルを開く場合は、確認する。

## 6. 実装の順番

1. 共通のモデルと読み書き（`src/application/`、画面なし、テスト付き）
2. Windows版の「開く」「保存」「名前を付けて保存」
3. Web版の読み込みとダウンロード
