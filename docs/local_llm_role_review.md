# Local LLM 役職レビュー

最終更新: 2026-12-19

## 1. 目的

決定論的な Multi-Agent 設計レビューに加えて、ローカル Ollama の同一モデルで
8 役職を順次レビューし、役職ごとの意見・根拠・懸念・代替案を表示する。

LLM の意見は参考情報であり、品質ゲートや安全判定は置き換えない。

## 2. 安全境界

- 既存の Ollama Provider のみ使用し、有料 API・クラウド LLM へフォールバックしない
- 既定では loopback（127.0.0.1 / localhost / ::1）のみ接続する
- 読み取り専用。ファイル・DB・Git・ワークスペースを変更しない
- Tool Calling は使わず、JSON 出力のレビューのみ生成する
- LLM 出力は JSON Schema と既存の `validate_opinion` で検証する
- 失敗時はその役職の決定論的意見へフォールバックし、理由を記録する
- 決定論的レビューが承認必須とした操作は、LLM が `requires_user_approval=false` としても承認必須のまま
- LLM は承認必要性を追加（エスカレーション）できるが、承認・通過させることはできない
- LLM の意見だけで品質ゲートを通過させない。`quality_gate.llm_used=false` を維持する

## 3. 実行方式

- 役職は既存の Role Registry（`core/agent_roles.py`）から取得する
- 同一モデルを役職ごとに 1 回ずつ順次実行する
- パラメータ: `num_ctx=4096`、`num_predict=512`、`temperature=0.2`
- 1 役職あたりの timeout（既定 120 秒）と、全体の時間上限（既定 300 秒）を設ける
- 最大役職数は 8（`--max-roles`）。上限を超えて実行しない
- 記録項目: モデル名、モデル応答のモデル名、実行時間、eval/prompt トークン数、成功/フォールバック理由

## 4. 出力検証

`OPINION_SCHEMA` から役職別の JSON Schema を生成し、プロンプトへ埋め込む。
`role` は役職キーに固定し、未定義フィールドを禁止する。

必須フィールド:

```json
{
  "role": "ceo",
  "opinion": "実装可能と判断する",
  "concerns": ["テストで回帰を確認する"],
  "alternatives": ["段階的にリリースする"],
  "rationale": "既存構成と整合するため",
  "confidence": 0.7,
  "risk": "low",
  "requires_user_approval": false
}
```

検証失敗（不正 JSON、欠落、型・enum・範囲違反、role 不一致）は
`deterministic_fallback` として扱い、`error` / `error_type` を残す。

## 5. 品質ゲートとの関係

| 項目 | 判定 |
|---|---|
| 決定論的レビュー | `deterministic` に保持 |
| 最終 `decision` | 決定論的判定を基本とし、LLM は `needs_user_approval` への追加のみ可能 |
| `quality_gate.llm_used` | 常に `false` |
| `quality_gate.llm_can_approve` | 常に `false` |
| `quality_gate.llm_can_escalate` | `true` |
| `verification.llm_used_for_quality_gate` | 常に `false` |

`quality_gate.passed` は決定論的判定が `approve` かつ承認不要の場合のみ `true`。
テスト結果・ruff・CI は引き続き独立した検証として扱う。

## 6. CLI

```bash
# 決定論的レビュー（従来どおり）
python3 -m ryotaos code design --task "ReactとFastAPIでTODO管理アプリを作って"

# ローカル LLM の役職別レビューを追加
python3 -m ryotaos code design \
  --task "ReactとFastAPIでTODO管理アプリを作って" \
  --llm --model gemma2:2b --max-roles 4 --timeout 60 --max-total-time 180

# JSON 出力
python3 -m ryotaos code design --task-file task.md --llm --json
```

`--llm` を指定しない場合の既存動作・出力形式は変更しない。
LLM が無効・未起動でも決定論的レビューへフォールバックして結果を返す。

## 7. モデル選択の目安（M4 / 24GB）

小規模モデルから検証し、必要に応じて `llm bench` で比較する。
モデルの自動ダウンロードは行わない。

- 最初の候補: `gemma2:2b`、`llama3.2:3b`、`qwen2.5-coder:7b`
- 余裕があれば: `qwen2.5-coder:14b`（設定の既定値）
- メモリ・速度は `python3 -m ryotaos llm status` / `llm bench` で確認する

## 8. 制限

- 同一モデルを順次実行した意見は独立検証ではない
- LLM の意味理解の正しさは保証しない。決定論的レビューとテストが基準
- LLM による自動修正・ファイル編集・commit / push / PR 作成は行わない
- 会議の進行・GUI 表示は別 Phase で扱う

## 9. テスト

```bash
python -m pytest tests/test_llm_role_review.py
```

- 同一モデル・順次実行・JSON Schema 検証・モデル名/実行時間の記録
- 不正 JSON・timeout・スキーマ違反時のフォールバック
- 最大役職数・全体時間上限
- 決定論的承認必須を LLM が覆せないこと
- LLM が承認必要性を追加できること
- LLM 無効時の CLI フォールバックと根拠表示
