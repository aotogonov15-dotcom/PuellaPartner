# Puella Partner

**キャラクターごとに会話を保存し、次に開いたときも同じ話の続きを楽しめる Windows アプリです。**

[Windows x64 版をダウンロード](https://github.com/aotogonov15-dotcom/PuellaPartner/releases/download/v0.1.0/PuellaPartner-v0.1.0-windows-x64.zip) · [使い方](docs/partner/README.txt) · [設計と検証](docs/partner/DESIGN.md) · [テストコード](tests/test_partner_desktop.py)

![Puella Partner の会話画面。夜空のうさぎと、あかりとの初回チャット](docs/partner/preview.png)

## まず試す

1. ZIP をすべて展開して **PuellaPartner.exe** を開きます。Python のインストールや API キーは不要です。
2. キャラクターを選び、**メイン会話を作成**します。星の話やあいさつを送ると、体験モードが定型文で応じます。
3. **会話の管理**で別の話題用にサブ会話を作ります。メインに戻って履歴が分かれていることを確認できます。
4. 一度終了してから開き直すと、保存された会話を再開できます。

配布版は署名なしの試用版です。Visual C++ ランタイムが必要な場合の対処と保存先は[使い方](docs/partner/README.txt)を参照してください。[チェックサムと Qt 対応ソース](https://github.com/aotogonov15-dotcom/PuellaPartner/releases/tag/v0.1.0)も用意しています。

## どこで処理するか

| 機能 | 使い始める条件 | データの扱い |
| --- | --- | --- |
| 体験モード | 起動直後から | あいさつなどに定型応答。ネットワーク通信なし |
| ローカル AI | LM Studio と対応モデルを各自で準備して有効化 | 同じ PC 上のサーバーに送信 |
| OpenAI API | 自分のキーを準備し、送信範囲と料金に同意して有効化 | OpenAI に送信。利用料金が発生する場合あり |
| 返答を読む | 保存後にボタンを押す | PC の Windows 音声で直近の返答全文を一度だけ読み上げ |

AI 接続は起動するたびに無効です。有効にすると入力・キャラクター設定・成功した会話の履歴・選択した記憶が送信対象になります。履歴はユーザーごとのローカル領域に保存します。データベースは暗号化していません。

## コードを読む

「送信ボタンを押した直後に閉じたら、どこまで会話が残るか」を軸に設計しました。入力の受理、返答の途中表示、保存済みの履歴を区別しています。

| 見どころ | 実装 |
| --- | --- |
| 入力を保存してから返答を開始する | [会話の状態管理](app/s1/controller.py) · [SQLite の書き込みと照合](app/s1/storage.py) |
| 有料接続の同意を再起動後に持ち越さない | [接続の有効化と失効](app/normal/session_runtime.py) |
| 未確定の文章を読み上げない | [保存済みの返答と Windows 音声](app/normal/partner_reader.py) |
| 配布ファイルに個人データを混ぜない | [ファイルを指定して組み立てるビルド](scripts/build_partner.py) |

## ソースから実行する

Windows x64、Python 3.11 以降を想定しています。配布 ZIP の Python は 3.14.11 です。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q tests/test_partner_desktop.py
.\.venv\Scripts\python.exe -B -m app.normal.partner
```

このリポジトリは個人開発プロジェクト Puella Partner の Windows 配布版です。配布に使った実装、ビルド手順、オフラインテストを収録しています。開発にはコード生成・検証支援として OpenAI Codex を利用しています。ライブラリの権利表示と対応ソースについては [THIRD_PARTY.txt](docs/partner/THIRD_PARTY.txt) を参照してください。
