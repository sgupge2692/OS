# API Contract Preservation

Coding Agent の実装前後で、Python の公開 API と既存テストの整合性を検証する。
LLM の自己申告には依存せず、`core/api_contract.py` の AST 比較と SHA-256 で判定する。

## 対象

- テストファイル（`test_*.py`, `*_test.py`, `tests/` 配下）を除く `.py`
- トップレベルの公開関数・公開クラス
- 公開クラスの `__init__` と公開メソッド
- 引数（位置専用・キーワード専用・可変長を含む）と戻り値注釈
- `benchmark_hidden_test.py` は比較対象から除外する

## 判定

- ファイル・関数・クラス・メソッドの削除、またはシグネチャ・戻り値注釈の変更は
  `breaking_changes` として記録する。
- 新しいファイル・シンボルの追加は互換性ありとして `added_symbols` に記録する。
- 既存テストの変更・削除は `test_integrity.unchanged = false` とする。新規テスト追加は許可する。
- リファクタ・公開 API 維持を求めるタスクでは、破壊的変更があると Agent の結果を
  `incomplete` にし、`approval_requests` に理由と変更内容を記録する。

## Agent と Benchmark

- 既存テストを編集・削除する Tool 呼び出しは Tool 層へ渡す前に拒否する。
- 結果に `api_contract`、`test_integrity`、`approval_requests` を含める。
- Benchmark レポートのケースごとに同じ情報を保存し、API 互換性または既存テスト保護に
  違反した場合は `task_success = false` とする。

## 例外契約と完了検証（2026-12-20）

- 公開関数・公開メソッド（クラスでは `__init__` と公開メソッド）の本体から送出される
  例外型を AST で抽出し、`raises` として比較する。直接 `raise` のほか、
  `raise ValueError(...)` の呼び出し型を記録する。
- 例外型の削除・変更はシグネチャ変更と同じ `breaking_changes` として扱う。
- 完了検証でも API 互換性と既存テスト不変性を確認し、破壊時は完了を拒否して
  承認要求を残す。検証結果は `completion_verification` に保存する。
