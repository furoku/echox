# EchoX

**EchoX** は、X（Twitter）でタイムラインの投稿にカーソルを置くだけで、自分の過去のXアーカイブから関連する思考ログをローカル環境で瞬時に召喚し、文脈に沿った返信ドラフトも作成できる Chrome 拡張機能＆ローカル検索エンジンです。

> **English Overview**
> EchoX is a privacy-first local recall & contextual draft engine for your X (Twitter) archive. Hovering over any post on X triggers a fast cosine-similarity search (`256`-dim Matryoshka embeddings stored in a compact `.npz` file) via a local FastAPI server and optional Ollama models (`embeddinggemma-2` / `gemma3:12b`). No tweet data or queries ever leave your machine.

---

## 主な特徴

- **ゼロクリックの記憶召喚**: X 上で投稿にホバーするだけで、関連する過去の自分の投稿を右下のパネルに浮かび上がらせます。
- **完全ローカル＆軽量**: 重いベクトルDBや Docker は不要。256次元マトリョーシカ表現（`float16`）により、数万件のログも数MBの NumPy ファイル（`echox_brain.npz`）1つに収まります。
- **Ollama 連携 + オフラインフォールバック**: Ollama（`embeddinggemma-2` / `gemma3:12b`）が起動していれば高精度な意味検索・返信ドラフト生成を行い、未起動時でも決定論的ハッシュ埋め込み（`local_hash_embed`）で即座に動作します。
- **セキュリティ設計**: Chrome 拡張の Closed Shadow DOM による DOM 隔離、`chrome-extension://` Origin 制限、DNS リバインディング対策、レートリミット、任意の `ECHOX_API_TOKEN` 認証を標準搭載しています。

---

## クイックスタート（3ステップ）

### 1. セットアップ
```bash
git clone https://github.com/furoku/echox.git
cd echox
make setup
```

高精度な意味検索・ドラフト生成を使う場合は、[Ollama](https://ollama.com/) をインストールしてモデルを取得します（未導入でもフォールバックモードで動作します）：
```bash
ollama pull embeddinggemma-2
ollama pull gemma3:12b
```

### 2. インデックスの構築
まずは同梱のサンプルデータで動作確認できます：
```bash
make demo-index
```

自分の X 公式アーカイブ（ZIP を解凍したフォルダ、または `data/tweets.js`）を使う場合：
```bash
python3 build_index.py --archive /path/to/your-x-archive
```
※ 同フォルダ内の `account.js` から X ハンドル名（`@username`）を自動検出し、`data/echox_brain.npz`・`data/echox_tweets.json`・`data/echox_meta.json` を生成します。

### 3. ローカルサーバー起動 & Chrome 拡張読み込み
```bash
make serve
```
1. Chrome で `chrome://extensions` を開く
2. 右上の **「デベロッパーモード」** をオンにする
3. **「パッケージ化されていない拡張機能を読み込む」** から本リポジトリの `extension/` フォルダを選択する
4. `https://x.com` を開き、タイムライン上の投稿にカーソルを乗せる

---

## ディレクトリ構成

```text
echox/
├── server.py               # FastAPI ローカル検索・ドラフト生成サーバー
├── build_index.py          # Xアーカイブ (tweets.js / account.js) / Markdown インデクサ
├── extension/              # Chrome 拡張機能 (Manifest V3)
│   ├── manifest.json
│   ├── background.js
│   ├── content.js
│   └── styles.css
├── examples/               # 動作確認用のダミー X アーカイブデータ
├── tests/                  # ユニットテスト・セキュリティテスト
├── Makefile
├── pyproject.toml
└── requirements.txt
```

---

## 環境変数（任意）

`.env.example` を参考に、必要に応じて設定できます。

| 変数名 | デフォルト値 | 説明 |
| :--- | :--- | :--- |
| `ECHOX_USERNAME` | (`account.js` から自動取得) | 表示およびリンク生成に使う X ハンドル名（`@` 不要） |
| `ECHOX_DATA_DIR` | `./data` | `echox_brain.npz` 等の格納ディレクトリ |
| `OLLAMA_EMBED_MODEL` | `embeddinggemma-2` | 埋め込みに使用する Ollama モデル名 |
| `OLLAMA_LLM_MODEL` | `gemma3:12b` | ドラフト生成に使用する Ollama モデル名 |
| `ECHOX_API_TOKEN` | (未設定) | 設定時、`/recall` と `/draft` に `X-EchoX-Token` ヘッダーを要求 |
| `ECHOX_ALLOWED_EXTENSION_ID` | (未設定) | 許可する Chrome 拡張 ID を固定する場合に指定 |

---

## テストの実行

```bash
make test
```

## License

[MIT License](LICENSE)
