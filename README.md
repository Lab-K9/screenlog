# ScreenLog

本人が許可した作業窓を既定で10秒ごとに確認するmacOS用の記録ツール。最初の観測、窓の切り替え、大きな画面変化を縮小JPEGとローカルOCRで保存する。

## 特徴

- **完全ローカル処理**: スクリーンショット・OCR処理はすべてローカルで完結（外部APIを使わない）
- **差分記録**: ScreenCaptureKitで単一の窓を確認し、変化が小さければOCR・画像保存を省く
- **診断可能な記録**: 空OCR・画面収録権限不足・メニューバーのみの疑いもログに残す
- **日本語・英語対応**: macOS Vision Frameworkによる高精度OCR
- **AI連携前提**: 蓄積されたログをAIに渡して作業時間をまとめられる

## 必要条件

- macOS 14.2以降
- Python 3.13
- 画面収録権限（Screen Recording）
- アクセシビリティ権限（Accessibility）

## インストール

```bash
# リポジトリをクローン
cd /path/to/screenlog

# 仮想環境を作成（推奨）
python3 -m venv venv
source venv/bin/activate

# 依存ライブラリをインストール
pip install -r requirements.txt
```

## 使い方

### 起動

常用は Mac アプリ版に寄せる。画面収録権限は `Terminal` や `python` と `ScreenLog.app` で別扱いになるため、常用入口を混ぜない。

```bash
./scripts/install-local-app.sh
open ~/Applications/ScreenLog.app
```

`install-local-app.sh` は `~/Applications/ScreenLog.app` に固定配置する。`ScreenLog Local Developer ID` というローカル署名IDがある場合は自動で使う（キーチェーン上で「信頼されていない」表示でも使う。Mac移行などで信頼設定だけ外れても署名と画面収録の権限には影響しないため）。別の配置先にしたい場合は `SCREENLOG_APP_DEST=/path/to/ScreenLog.app ./scripts/install-local-app.sh` を使う。

ログイン時に自動起動したい場合:

```bash
./scripts/install-launch-agent.sh
./scripts/uninstall-launch-agent.sh
```

CLI は開発・診断用として使う。

```bash
# バックグラウンド起動、またはCLIで直接実行
./scripts/start-background.sh
python -m screenlog.main

# 同じ画面が続く場合は5分ごとにv2ログを分割保存
python -m screenlog.main --flush-interval 300

# 1回だけキャプチャして終了
python -m screenlog.main --once

# ウィンドウ判定・権限・直近ログを診断
python -m screenlog.doctor

# 設定をファイルに保存（次回以降のデフォルトになる）
python -m screenlog.main --flush-interval 300 --save-config
```

### 停止

Macアプリ版はメニューバーの「一時停止」で一時休止でき、「終了」で停止する。CLI直実行は `Ctrl+C`、バックグラウンド起動スクリプトは `./scripts/stop.sh` で停止する。

### ログの確認

ログは `~/Library/Application Support/ScreenLog/logs/` に日付別のJSONLファイルとして保存される。

```bash
# 今日のログを確認
cat ~/Library/Application\ Support/ScreenLog/logs/$(date +%Y-%m-%d).jsonl

# 整形して表示
cat ~/Library/Application\ Support/ScreenLog/logs/$(date +%Y-%m-%d).jsonl | jq .
```

## 記録する範囲の設定

`~/Library/Application Support/ScreenLog/config.json` に許可するBundle IDを追加して、ScreenLogを再起動する。初期状態では許可アプリが空で、画像・OCR・窓タイトルの保存は始まらない。以下はTextEditのみを許可する例。

```json
{
  "allowed_bundle_ids": ["com.apple.TextEdit"],
  "excluded_bundle_ids": [],
  "idle_threshold_seconds": 600,
  "interaction_events": false,
  "file_roots": [],
  "excluded_file_paths": [],
  "retention_days": 30,
  "image_retention_days": 30
}
```

旧版の設定に `allowed_bundle_ids` がない場合は、更新後の画面記録が停止する。メニューバーは「画面記録停止（許可リスト未設定）」を表示し、「画面記録を再開するには」から設定手順を確認できる。CLIにも同じ理由と設定ファイルの場所が出る。イベントには内容を含まない `allowlist_required` が残る。再開するには本人が許可するBundle IDを選んで設定に追加し、ScreenLogを再起動する。`[]` は明示的な停止設定として扱う。

旧設定に `"interval": 60` や `"retention_days": 400` がある場合、更新時に書き換えず、実行時もそれぞれ60秒間隔と400日のログ・イベント保持を適用する。10秒間隔を使う場合は、本人が `interval` を10に変更する。画像保持日数は `image_retention_days` で個別に設定する。

- 画面記録には macOSの「画面収録」と「アクセシビリティ」が必要。許可を確認できない場合は、内容を含まない状態行を残す。CLIの `--once` では画面確認を1回だけ行う。
- 操作イベントを有効にするには `"interaction_events": true` に設定する。macOSの「入力監視」と「アクセシビリティ」が必要。許可した前面アプリで対象を確認できたマウスクリックについて、ボタン種別、Bundle ID、PID、窓IDを記録する。アクセシビリティ上でメニュー項目と確認できるクリックは `menu_item_click` になる。メニューコマンドが実行されたかは確認しない。入力内容、キー、クリップボード、クリック座標、項目ラベルは操作イベントに保存しない。
- ファイルイベントを有効にするには `file_roots` に絶対ディレクトリを最大4個指定する。顧客隔離領域や機密ファイルはルートの外に置くか、`excluded_file_paths` に絶対パスで指定する。隠しファイル、既知の機密名・鍵ファイル、ScreenLogの保存先、シンボリックリンク、複数のハードリンクを持つファイル、別ボリュームへの境界は走査対象から外す。走査対象は、機密ファイルが混ざらない専用フォルダに絞る。

## 取得と除外

- 既定の10秒間隔では前面アプリの切り替えを約1秒ごとに確認して早めに記録する。同一アプリ内の窓切り替えと画面変化は設定した観測間隔で確認する。10秒を超える間隔を設定した場合は、その間隔でアプリ切り替えも確認する。単一窓を長辺384px以下で確認し、32×32の色サムネイルを、最後のJPEGの元になった画像を同じ寸法に縮小した署名と比べる。差が小さければ原寸取得、JPEG生成、OCRを省く。縮小画像で差が出た場合は原寸から同じ縮小経路で照合し、変更が確認できたときだけOCRと保存を行う。取得除外、失敗、長い観測間隔の後は比較をやり直す。
- 一時停止、離席、ロック、スリープ、システムの認証画面、セキュア入力、登録外・除外アプリでは内容の保存を止める。前面アプリと窓を特定できない場合、アクセシビリティ情報が不足する場合、観測中に対象が変わった場合も同様。画面全体への切り替えは行わない。アプリ内独自の認証画面や機密表示はOSで識別できない場合があるため、混在するアプリは許可リストから外す。窓の子要素を検査できない場合やWeb表示領域を検出した場合は原寸取得前に除外する。OCRが空・失敗・判定不能の場合は、JPEG・窓タイトル・OCRを保存せず、理由だけを残す。
- ファイルは画面の安全確認が通ったときに、10秒以上の間隔でメタデータを比較する。初めて見えたファイルは `appeared`、更新は `updated`、同じファイルを同一ルート内の別パスに観測した場合は `moved`、見えなくなった場合は `disappeared` と記録する。パスとファイルはプロセス稼働中だけ有効な不透明IDで示し、サイズと更新時刻を保存する。初回、除外や走査失敗の後は基準を作り直す。走査には時間・深さ・件数の上限がある。間隔内で完結した変更や、別ルートをまたぐ移動の対応付けは拾えない。
- 観測間に消える表示、小さな画面変化、キー操作によるメニュー選択、対象を特定できないクリックは拾えない。許可窓に表示された入力中の通常テキストや、貼り付け後に表示された文字は画像・OCRに含まれることがある。音声は取得しない。

## ログ形式と照合

保存先は `~/Library/Application Support/ScreenLog/` 配下。

| 保存先 | 内容 |
| --- | --- |
| `events/YYYY-MM-DD.jsonl` | 画面確認、操作、ファイル比較、停止・再開、欠損の状態。新規フレームの行には許可窓のタイトル・OCR・画像への参照が入る。 |
| `logs/YYYY-MM-DD.jsonl` | 日次サマリー向けの従来のv2形式。新しい行には `segment_id` と、画像がある場合は `frame_id` が付く。継続は終了時刻と観測回数を更新し、既定5分または区切りで保存する。 |
| `images/YYYY-MM-DD/` | 縮小JPEG。継続中の同じフレームは1枚を参照する。横幅が1600pxを超える場合は幅を半分にする。 |
| `tmp/` | 旧版の一時PNGを起動時に整理する。新しい画像確認とOCRの中間データはメモリ内で処理する。 |

各イベントにはオフセット付きISO 8601の `observed_at`、プロセスごとの `session_id`、`sequence`、一意な `event_id` が付く。画面とv2ログは `segment_id` と `frame_id` でつなげられる。AI対話や会議ログと照合する場合は時刻をUTCにそろえ、近い観測のBundle IDや窓IDを補助に使う。ファイルイベントの時刻は観測時刻。上位設計は [Meeting CopilotのAI Context Workstation構想](https://github.com/Lab-K9/meeting-copilot/blob/main/docs/context-workstation/PROGRAM.md) を参照。

`screen_probe` の `unchanged` は比較に成功したことを示す。取得不可や除外には個別の状態が入り、設定した確認間隔より5秒を超える遅れや時計の逆行は `screen_gap` になる。停止中や書き込みが失敗した時間は行が欠ける場合がある。欠けた時間は無変化として補完しない。

文字ログとイベントは `retention_days`、画像は `image_retention_days` で起動時と日付切り替え時に削除する。既定はそれぞれ30日。画像の保持期間を短くした場合、ログから参照できなくなった画像が出る。従来の分単位サマリーは概算なので、短い切り替えの確認にはイベント時刻を使う。

## AIによる作業まとめ

ログファイルをAI（Claude等）に直接渡す代わりに、まずLLM向けMarkdownへ整形する：

```bash
python -m screenlog.summarize
python -m screenlog.summarize -d 2026-05-12 -n 3
```

毎日確認するための日次サマリーを `~/daily-notes/JOURNAL/Daily/` に保存する：

```bash
python -m screenlog.summarize --daily-note
python -m screenlog.summarize -d 2026-05-12 --daily-note
```

日次サマリーには、推定プロジェクト、時間帯別の作業、怪しい判定、確認メモが含まれる。ログ品質のズレに気づいたらIssueや改善メモにする。

推定プロジェクトやトピックの辞書は外部設定で調整できる:

```bash
venv/bin/python -m screenlog.project_rules --init
```

設定ファイルは `~/Library/Application Support/ScreenLog/summary-rules.json` に作られる。`project_keywords` にプロジェクト名とキーワードを追加すると、日次サマリーの推定プロジェクトに反映される。

出力をAIに渡して、以下のようなプロンプトで要約させる：

```
以下は今日の作業ログです。JSONLファイルの各行がスクリーンショットから取得した情報です。
これを読み取って、何時から何時に何をしていたかを時系列でまとめてください。
細かいエントリは適宜集約し、作業の切り替わりがわかるようにしてください。

---
[JSONLファイルの内容をここに貼り付け]
```

### 診断

記録が止まった理由やログの鮮度は、次のコマンドで確認できる。

```bash
python -m screenlog.doctor
python -m screenlog.doctor --json
```

通常出力とJSONの `current_capture_status` は、記録と共通の許可・権限・アクセシビリティ判定の結果を示す。診断では画像やOCRを取得せず、窓タイトル・他の画面にある候補・過去のエラー本文も表示しない。実際の保存状況は `events/` の状態で確認する。

`health_status` が `screen_permission_denied` の場合は画面収録権限を確認する。`capture_unhealthy` の場合は直近の `latest_capture_status` / `latest_capture_suspicious` を確認する。`stale_log` の場合は常駐プロセス、flush interval、直近の `capture_status` を確認する。

## テスト

```bash
venv/bin/python -m unittest discover -s tests -v
venv/bin/python -m compileall screenlog
```

MacBookでOrcaのみを試す場合の設定は、`allowed_bundle_ids` を `["com.stablyai.orca"]`、`interval` を `10`、`interaction_events` を `false`、`file_roots` を `[]` にする。撮影前にOrcaの前面窓を確認できた場合だけ、変化時に画像とOCRを保存する。Orcaの表示が `AXWebArea` と判定された場合は安全側で停止するため、MacBookでの撮影可否は実機試験で確認する。

MacBookで実機試験を行う際は、個人情報・実案件・認証画面を含まない合成専用の通常Orca窓を前面にする。初回の `captured` で画像と合成OCRが各1件保存されること、窓を変えずに次の10秒確認で `unchanged` となり画像が増えないこと、合成文字や表示領域を大きく変更した次の確認で再び `captured` となり新しいフレームIDの画像とOCRが残ることを確認する。判定不能の場合はステータスを記録して試験を止める。操作・ファイル記録は試験中も無効にする。

合成テストでは、他アプリの重なり・別モニター・前面切り替え・画面収録またはアクセシビリティの権限拒否を再現し、Orca以外の画像・OCR・タイトルを記録しないことを確認する。[旧設定での変更前後のメニュー表示（合成）](docs/evidence/menu-migration.png)

## ビルド

`venv` は macOS Framework版のPython 3.13で作る。py2app 0.28.10は `zlib` が組み込みのスタンドアロン版Pythonではアプリを組み立てられない。

```bash
./scripts/build-app.sh
./scripts/install-local-app.sh
SCREENLOG_CODESIGN_IDENTITY="<codesign identity>" ./scripts/build-app.sh
SCREENLOG_CODESIGN_IDENTITY="<Apple Developer ID identity>" SCREENLOG_REQUIRE_TEAM_ID=1 ./scripts/build-app.sh
SCREENLOG_CODESIGN_IDENTITY="<Apple Developer ID identity>" SCREENLOG_EXPECTED_TEAM_ID="<Team ID>" ./scripts/build-app.sh
```

`scripts/build-app.sh` は py2app ビルド、PyObjCToolsの同梱、バンドル内Pythonだけでのimport確認、codesign検証まで実行する。`SCREENLOG_REQUIRE_TEAM_ID=1` または `SCREENLOG_EXPECTED_TEAM_ID` を指定すると、Apple発行証明書由来の `TeamIdentifier` がないビルドを失敗扱いにできる。

個人利用ではApple Developer IDは必須ではない。安定運用では `install-local-app.sh` で同じパスに上書きし、同じローカル署名IDを使い続ける。

## 権限設定

本人が許可範囲を設定したあと、常用する入口について必要な権限を確認する。

1. **画面収録（Screen Recording）**
   - システム設定 > プライバシーとセキュリティ > 画面収録
   - 常用する `ScreenLog.app` を許可
   - 権限変更後は `ScreenLog.app` を再起動する

2. **アクセシビリティ（Accessibility）**
   - システム設定 > プライバシーとセキュリティ > アクセシビリティ
   - 常用する `ScreenLog.app` を許可

3. **入力監視（操作イベントを有効にした場合）**
   - システム設定 > プライバシーとセキュリティ > 入力監視
   - 設定を変更したらScreenLogを再起動する

Macアプリを再ビルドして置き換える場合は、同じBundle IDと安定したコード署名を維持する。ad-hoc署名やローカル自己署名証明書では `TeamIdentifier` が `not set` になり、macOSの権限紐付けが不安定になりやすい。本番運用ではApple発行のDeveloper ID証明書を使い、`SCREENLOG_REQUIRE_TEAM_ID=1` 付きでビルドする。

## ライセンス

MIT License
