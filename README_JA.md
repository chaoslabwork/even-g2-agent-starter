# Even Realities G2 × ローカルAIエージェント連携 スターターキット

Even Realities G2 の **Custom Agent**・**Terminal Mode (`even-terminal` / ACP)**・**Even Hub ダッシュボードウィジェット** を安全に連携させるための、汎用 Python テンプレート一式です。

## 収録ファイル
- `server.py` : OpenAI 互換 API（`/v1/chat/completions`, `/v1/models`）・セッション維持（`セッションリセット` / `reset session` 対応・45秒タイムアウト）・音声メモ CRUD（`/v1/memo`）・`.py` スクリプトのホワイトリスト検証（`allowed_scripts`）・ウィジェット用読み取り専用エンドポイント（`/v1/widget`）。`CONNECTION_TOKEN` と `WIDGET_TOKEN` の分離、Swagger/OpenAPI 無効化（404）を実装済み。
- `agy_acp_wrapper.py` : `even-terminal` 経由の ACP (`stdio` JSON-RPC) ラッパー。起動時の `--sandbox` デフォルト強制付与（`EVEN_AGENT_SANDBOX=1`）、`session/new` 応答保留付きのモデル自動固定（`session/set_model`）、読み取り専用ツール（`read,search`）自動承認に対応（`EVEN_AGENT_JA_PERMISSION=1` 指定で承認 UI の日本語化も可）。
- `widget_template/` : Even Hub SDK 用テンプレート（`manifest.json`, `layout.json`, `app.json`）。
- `config.example.json` : 設定テンプレート（`config.json` にコピーして使用）。
- `test_starter_kit.py` : トークン分離・`/docs` 404・セッションリセット・ホワイトリスト・音声メモ CRUD・ACP ラッパーモック（`--sandbox` 付与＆モデル設定）の自己検証テスト。

## クイックスタート
```bash
pip install -r requirements.txt
cp config.example.json config.json
python test_starter_kit.py
python server.py
```

## セキュリティ設計（Tailscale Funnel 限定公開）
- 外部へ公開するのは **`/v1/widget` のみ** とし、`/v1/chat/completions` や `/v1/memo`・Terminal Mode (`3600`) は Tailscale 私設網（`100.64.0.0/10`）内に閉じます。
```bash
tailscale funnel --bg --set-path=/v1/widget http://127.0.0.1:18789/v1/widget
```

## 免責事項・ライセンス
本キットは MIT ライセンスのもと現状有姿（AS IS）で提供されます。エンドポイント公開時は必ずご自身の環境で `tailscale funnel status` およびファイアウォール設定をご確認のうえ、自己責任でご使用ください。


---

## 個別の自動化ツール作成・Windows `.exe` 化のご相談

本ツールの個別カスタマイズや、「手元の Python スクリプトを非破壊（Dry-Run・バックアップ付き）の Windows GUI `.exe` にしたい」といったスポット相談も受け付けています。

- **対応範囲:** ローカル完結の Python 修正・安全化 / Dry-Run 付きファイル・CSV 一括処理 / 単体 GUI `.exe` 化（買い切り・ダミーデータ開発前提・目安 ¥15,000〜）
- **[自動化ツール作成・スクリプト修正のご相談フォーム](https://forms.gle/yQUyNP86AiFNvx8HA)**（返信目安：24〜48時間以内）
