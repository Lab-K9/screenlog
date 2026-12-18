# PR #22 レビュー指摘の回帰検証

すべて合成データを使用。macOSの画面取得・権限設定・実ログへのアクセスは行っていない。

`venv/bin/python -m unittest tests.test_review_regressions -v` を、修正前 `937e974` の隔離展開と修正後の専用作業ツリーで実行した。修正前に回帰テストを作成して実行し、最終の同じテストファイルでも再現を確認した。

| ケース | 修正前 | 修正後 |
| --- | --- | --- |
| フォーカスがAXWindow自身でAXChildren未対応 | `captured` | `ax_children_unavailable`。縮小・原寸取得、OCR、保存の各呼び出しなし |
| OCRが空白・信頼度なし・例外 | 空白と信頼度なしで `captured`。例外は `ocr_failed` | `empty_ocr`、`ocr_unverified`、`ocr_failed`。JPEG、タイトル、OCR本文なし |
| 診断の通常出力とJSON | Orca前面・他アプリ前面・画面収録拒否のすべてで合成タイトルが出力され、過去のエラー本文も出力 | 現在の判定を `ready`、`app_excluded`、`screen_permission_denied` で出力し、タイトル・エラー本文は出力しない |
| 縮小A → 原寸・保存B → 縮小A | `captured → unchanged → unchanged` | `captured → captured → unchanged`。保存Bと保存Aの2フレームを確認 |
| 検査できるOrca窓の初回・無変化・変化、AXWebArea・探索上限・同名窓 | 既存挙動を確認 | AXの結果を `ready` に置き換えず、属性の合成応答を本番の判定関数で処理。通常窓の順序は `captured → unchanged → captured`、除外3条件では追加取得なし |

最終の回帰テスト5件は、修正前で11失敗（サブテストと呼び出し確認を含む）、修正後で全件成功。修正後の全テストは111件成功。実機試験は未実施。
