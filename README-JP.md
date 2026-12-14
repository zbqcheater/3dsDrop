# 3dsDrop

[中文说明](./README.md) | [English](./README-EN.md)

3DS 向けのローカル Web ファイル転送ツールです。クラウドサーバー不要で、パソコン上で直接動作します。

## 主な機能

- **FTP ファイルマネージャー（3DS `ftpd`）**：パソコンと 3DS の SD カードを 2 ペインで表示し、ドラッグ感覚でアップロード／ダウンロードできます。`MLSD` / `LIST` 対応、自動再接続、進捗・速度表示、キャンセルに対応。
- **FBI Remote Install**：FBI の `Remote Install`（TCP 5000 + HTTP）で `.cia` / `.tik` / `.cetk` / `.3dsx` を直接インストールできます。
- **依存ライブラリなし**：Python 標準ライブラリのみで動作します（Python 3.10〜3.15 対応）。

## 使い方（Windows）

1. [Python 3](https://www.python.org/downloads/) をインストールします。
2. **`start.bat`** をダブルクリックするか、`python app.py` を実行します。
3. ブラウザで `http://127.0.0.1:8765/` が開きます。

### FTP で転送する場合

1. 3DS で `ftpd` を起動し、表示された IP アドレスを確認します。
2. 接続バーに IP を入力して **接続** をクリックします（ポート `21`、ユーザー `anonymous`、パスワード空欄）。
3. 左側でパソコンのファイルを選び、右側で 3DS の保存先フォルダを開いて **アップロード** をクリックします。

## テスト

```bash
python -m unittest discover -s tests -v
```

## ライセンス

GPLv3（[LICENSE](./LICENSE) を参照）。
