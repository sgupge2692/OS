"""筋トレ・体重・体調の CLI。"""

from __future__ import annotations

import argparse
import json
from datetime import date

from core.config import Settings
from core.fitness import SESSION_KINDS, FitnessStore, fitness_analytics


def add_fitness_parser(sub: argparse._SubParsersAction) -> None:
    fitness = sub.add_parser("fitness", help="筋トレ・体重・体調の記録")
    fitness_sub = fitness.add_subparsers(dest="fitness_command", required=True)

    exercise = fitness_sub.add_parser("exercise", help="種目マスタ")
    exercise_sub = exercise.add_subparsers(dest="exercise_command", required=True)

    exercise_add = exercise_sub.add_parser("add", help="種目を追加する")
    exercise_add.add_argument("name", help="種目名")
    exercise_add.add_argument("--muscle-group", dest="muscle_group", help="部位")
    exercise_add.add_argument(
        "--unit",
        choices=("kg", "bodyweight", "machine", "other"),
        default="kg",
        help="重量の単位 (既定: kg)",
    )
    exercise_add.add_argument("--notes", help="メモ")
    exercise_add.add_argument("--json", action="store_true", help="JSON で出力する")

    exercise_list = exercise_sub.add_parser("list", help="種目一覧")
    exercise_list.add_argument("--muscle-group", dest="muscle_group", help="部位で絞り込む")
    exercise_list.add_argument("--json", action="store_true", help="JSON で出力する")

    log = fitness_sub.add_parser("log", help="セットを記録する")
    log.add_argument("exercise", help="種目名 / 種目ID")
    log.add_argument("--date", help="実施日 (既定: 今日)")
    log.add_argument("--weight", type=float, help="重量(kg)。自重種目は省略")
    log.add_argument("--reps", type=int, required=True, help="回数")
    log.add_argument("--rpe", type=float, help="RPE (1〜10)")
    log.add_argument("--kind", choices=SESSION_KINDS, help="区分 (push/pull/legs など)")
    log.add_argument("--warmup", action="store_true", help="ウォームアップとして記録する")
    log.add_argument("--notes", help="メモ")
    log.add_argument("--json", action="store_true", help="JSON で出力する")

    sets = fitness_sub.add_parser("sets", help="セット履歴")
    sets.add_argument("--exercise", help="種目で絞り込む")
    sets.add_argument("--since", help="この日以降 (YYYY-MM-DD)")
    sets.add_argument("--limit", type=int, default=50, help="最大件数 (既定: 50)")
    sets.add_argument("--json", action="store_true", help="JSON で出力する")

    body = fitness_sub.add_parser("body", help="体重・体脂肪率")
    body_sub = body.add_subparsers(dest="body_command", required=True)

    body_log = body_sub.add_parser("log", help="体重・体脂肪率を記録する")
    body_log.add_argument("--date", help="測定日 (既定: 今日)")
    body_log.add_argument("--weight", type=float, help="体重(kg)")
    body_log.add_argument("--fat", type=float, help="体脂肪率(%)")
    body_log.add_argument("--notes", help="メモ")
    body_log.add_argument("--json", action="store_true", help="JSON で出力する")

    body_list = body_sub.add_parser("list", help="体重・体脂肪率の履歴")
    body_list.add_argument("--limit", type=int, default=50, help="最大件数 (既定: 50)")
    body_list.add_argument("--json", action="store_true", help="JSON で出力する")

    wellness = fitness_sub.add_parser("wellness", help="睡眠・疲労")
    wellness_sub = wellness.add_subparsers(dest="wellness_command", required=True)

    wellness_log = wellness_sub.add_parser("log", help="睡眠時間・疲労度を記録する")
    wellness_log.add_argument("--date", help="記録日 (既定: 今日)")
    wellness_log.add_argument("--sleep", type=float, help="睡眠時間(時間)")
    wellness_log.add_argument("--fatigue", type=int, help="疲労度 (1〜10)")
    wellness_log.add_argument("--notes", help="メモ")
    wellness_log.add_argument("--json", action="store_true", help="JSON で出力する")

    status = fitness_sub.add_parser("status", help="期間別のサマリ")
    status.add_argument("--days", type=int, default=7, help="集計日数 (既定: 7)")
    status.add_argument("--today", help="基準日 (既定: 今日)")
    status.add_argument("--json", action="store_true", help="JSON で出力する")

    suggest = fitness_sub.add_parser("suggest", help="漸進的負荷の目安")
    suggest.add_argument("exercise", help="種目名 / 種目ID")
    suggest.add_argument("--json", action="store_true", help="JSON で出力する")

    analytics = fitness_sub.add_parser("analytics", help="期間別のトレーニング分析")
    analytics.add_argument("--days", type=int, default=28, help="集計日数 (既定: 28)")
    analytics.add_argument("--today", help="基準日 (既定: 今日)")
    analytics.add_argument("--json", action="store_true", help="JSON で出力する")


def _store(settings: Settings) -> FitnessStore:
    return FitnessStore(settings.data_root / "fitness.db")


def _fmt_weight(value: float | None, unit: str) -> str:
    if value is None:
        return "自重" if unit == "bodyweight" else "-"
    return f"{value:g}kg"


def _print_analytics(report: dict) -> None:
    period = report["period"]
    totals = report["totals"]
    print(f"期間: {period['start']} 〜 {period['end']}（{period['days']}日）")
    if not report.get("available"):
        for warning in report.get("warnings") or []:
            print(f"注意: {warning}")
        return
    print(
        f"セッション: {totals['sessions']} / セット: {totals['working_sets']} / "
        f"回数: {totals['reps']} / ボリューム: {totals['volume_kg']:g}kg"
    )
    print(
        f"トレーニング日数: {totals['training_days']} "
        f"（週あたり {totals['training_days_per_week']:g} 日）"
    )
    if totals.get("volume_change_pct") is not None:
        print(f"ボリューム変化（前期間比）: {totals['volume_change_pct']:+.1f}%")
    if report.get("by_muscle"):
        print("部位別:")
        for item in report["by_muscle"]:
            print(
                f"  - {item['muscle_group']}: {item['sets']}セット / "
                f"{item['volume_kg']:g}kg"
            )
    if report.get("by_exercise"):
        print("種目別:")
        for item in report["by_exercise"][:5]:
            best = (
                f"{item['best_weight_kg']:g}kg"
                if item.get("best_weight_kg") is not None
                else "-"
            )
            print(
                f"  - {item['exercise']}: {item['sets']}セット / "
                f"{item['volume_kg']:g}kg / 最高 {best}"
            )
    if report.get("personal_records"):
        print("推定1RMの最高記録:")
        for item in report["personal_records"][:5]:
            print(
                f"  - {item['exercise']}: {item['weight_kg']:g}kg × {item['reps']}回 "
                f"（推定 {item['estimated_1rm_kg']:g}kg, {item['performed_on']}）"
            )
    body = report.get("body") or {}
    if body.get("weight_latest_kg") is not None:
        change = body.get("weight_change_kg")
        suffix = f"（変化 {change:+.2f}kg）" if change is not None else ""
        print(f"体重: {body['weight_latest_kg']:g}kg{suffix}")
    if body.get("body_fat_latest_pct") is not None:
        change = body.get("body_fat_change_pct")
        suffix = f"（変化 {change:+.2f}%）" if change is not None else ""
        print(f"体脂肪率: {body['body_fat_latest_pct']:g}%{suffix}")
    wellness = report.get("wellness") or {}
    if wellness.get("avg_sleep_hours") is not None:
        print(f"平均睡眠時間: {wellness['avg_sleep_hours']:g}時間")
    if wellness.get("avg_fatigue") is not None:
        print(f"平均疲労度: {wellness['avg_fatigue']:g}/10")
    for item in report.get("highlights") or []:
        print(f"- {item}")
    for warning in report.get("warnings") or []:
        print(f"注意: {warning}")


def run_fitness(args, settings: Settings) -> int:
    if args.fitness_command == "analytics":
        report = fitness_analytics(
            settings.data_root / "fitness.db",
            days=args.days,
            today=args.today,
        )
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
            return 0
        _print_analytics(report)
        return 0
    store = _store(settings)

    if args.fitness_command == "exercise":
        return _run_exercise(args, store)
    if args.fitness_command == "log":
        return _run_log(args, store)
    if args.fitness_command == "sets":
        return _run_sets(args, store)
    if args.fitness_command == "body":
        return _run_body(args, store)
    if args.fitness_command == "wellness":
        return _run_wellness(args, store)
    if args.fitness_command == "status":
        return _run_status(args, store)
    if args.fitness_command == "suggest":
        return _run_suggest(args, store)

    raise ValueError(f"不明な fitness コマンドです: {args.fitness_command}")


def _run_exercise(args, store: FitnessStore) -> int:
    if args.exercise_command == "add":
        exercise = store.add_exercise(
            name=args.name,
            muscle_group=args.muscle_group,
            unit=args.unit,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(exercise.to_dict(), ensure_ascii=False))
        else:
            group = f" [{exercise.muscle_group}]" if exercise.muscle_group else ""
            print(f"種目追加: [{exercise.id[:8]}] {exercise.name}{group} ({exercise.unit})")
        return 0

    if args.exercise_command == "list":
        exercises = store.list_exercises(muscle_group=args.muscle_group)
        if args.json:
            print(json.dumps([exercise.to_dict() for exercise in exercises], ensure_ascii=False))
            return 0
        if not exercises:
            print("種目は登録されていません")
            return 0
        print(f"{'ID':8} {'GROUP':16} {'UNIT':10} NAME")
        for exercise in exercises:
            print(
                f"{exercise.id[:8]:8} {(exercise.muscle_group or '-'):16} "
                f"{exercise.unit:10} {exercise.name}"
            )
        return 0

    raise ValueError(f"不明な exercise コマンドです: {args.exercise_command}")


def _run_log(args, store: FitnessStore) -> int:
    workout_set = store.log_set(
        exercise=args.exercise,
        performed_on=args.date or date.today(),
        weight_kg=args.weight,
        reps=args.reps,
        rpe=args.rpe,
        kind=args.kind,
        is_warmup=args.warmup,
        notes=args.notes,
    )
    if args.json:
        print(json.dumps(workout_set.to_dict(), ensure_ascii=False))
    else:
        warmup = " (warmup)" if workout_set.is_warmup else ""
        rpe = f" @RPE{workout_set.rpe:g}" if workout_set.rpe is not None else ""
        print(
            f"記録: {workout_set.performed_on} {workout_set.exercise_name} "
            f"set{workout_set.set_index} "
            f"{_fmt_weight(workout_set.weight_kg, workout_set.unit)} x "
            f"{workout_set.reps}{rpe}{warmup}"
        )
    return 0


def _run_sets(args, store: FitnessStore) -> int:
    sets = store.list_sets(exercise=args.exercise, since=args.since, limit=args.limit)
    if args.json:
        print(json.dumps([workout_set.to_dict() for workout_set in sets], ensure_ascii=False))
        return 0
    if not sets:
        print("セット記録はありません")
        return 0
    print(f"{'DATE':12} {'EXERCISE':20} {'SET':3} {'WEIGHT':8} {'REPS':4} RPE")
    for workout_set in sets:
        weight = _fmt_weight(workout_set.weight_kg, workout_set.unit)
        rpe = "-" if workout_set.rpe is None else f"{workout_set.rpe:g}"
        warmup = "*" if workout_set.is_warmup else ""
        print(
            f"{workout_set.performed_on:12} {workout_set.exercise_name:20} "
            f"{workout_set.set_index:3} {weight:8} {workout_set.reps:4} {rpe}{warmup}"
        )
    return 0


def _run_body(args, store: FitnessStore) -> int:
    if args.body_command == "log":
        metric = store.log_body(
            measured_on=args.date or date.today(),
            weight_kg=args.weight,
            body_fat_pct=args.fat,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(metric.to_dict(), ensure_ascii=False))
        else:
            values = []
            if metric.weight_kg is not None:
                values.append(f"{metric.weight_kg:g}kg")
            if metric.body_fat_pct is not None:
                values.append(f"{metric.body_fat_pct:g}%")
            print(f"身体記録: {metric.measured_on} {' / '.join(values)}")
        return 0

    if args.body_command == "list":
        metrics = store.list_body_metrics(limit=args.limit)
        if args.json:
            print(json.dumps([metric.to_dict() for metric in metrics], ensure_ascii=False))
            return 0
        if not metrics:
            print("身体記録はありません")
            return 0
        print(f"{'DATE':12} {'WEIGHT':8} {'FAT':6} NOTES")
        for metric in metrics:
            weight = "-" if metric.weight_kg is None else f"{metric.weight_kg:g}kg"
            fat = "-" if metric.body_fat_pct is None else f"{metric.body_fat_pct:g}%"
            print(f"{metric.measured_on:12} {weight:8} {fat:6} {metric.notes or ''}")
        return 0

    raise ValueError(f"不明な body コマンドです: {args.body_command}")


def _run_wellness(args, store: FitnessStore) -> int:
    if args.wellness_command == "log":
        log = store.log_wellness(
            logged_on=args.date or date.today(),
            sleep_hours=args.sleep,
            fatigue=args.fatigue,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(log.to_dict(), ensure_ascii=False))
        else:
            values = []
            if log.sleep_hours is not None:
                values.append(f"睡眠 {log.sleep_hours:g}h")
            if log.fatigue is not None:
                values.append(f"疲労 {log.fatigue}/10")
            print(f"体調記録: {log.logged_on} {' / '.join(values)}")
        return 0

    raise ValueError(f"不明な wellness コマンドです: {args.wellness_command}")


def _run_status(args, store: FitnessStore) -> int:
    summary = store.summary(days=args.days, today=args.today)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    period = summary["period"]
    print(f"期間: {period['start']} 〜 {period['end']} ({period['days']}日)")
    print(
        f"トレーニング: {summary['sessions']} セッション / "
        f"{summary['training_days']} 日 / 連続 {summary['consecutive_days']} 日"
    )
    print(
        f"セット: {summary['working_sets']} / レップ: {summary['reps']} / "
        f"ボリューム: {summary['volume_kg']:g}kg"
    )
    for item in summary["by_kind"]:
        print(f"  {item['kind']}: {item['sessions']} 回 / {item['sets']} セット")
    for item in summary["by_muscle"]:
        print(
            f"  {item['muscle_group']}: {item['sets']} セット / "
            f"{item['reps']} レップ / {item['volume_kg']:g}kg"
        )
    body = summary["body"]
    if body["weight_kg"] is not None:
        change = body["weight_change_kg"]
        suffix = f" ({change:+g}kg)" if change is not None else ""
        print(f"体重: {body['weight_kg']:g}kg{suffix}")
    if body["body_fat_pct"] is not None:
        change = body["body_fat_change_pct"]
        suffix = f" ({change:+g}%)" if change is not None else ""
        print(f"体脂肪率: {body['body_fat_pct']:g}%{suffix}")
    wellness = summary["wellness"]
    if wellness:
        print(
            f"体調: 睡眠 {wellness['sleep_hours'] if wellness['sleep_hours'] is not None else '-'}h / "
            f"疲労 {wellness['fatigue'] if wellness['fatigue'] is not None else '-'}/10"
        )
    for warning in summary["warnings"]:
        print(f"警告: {warning}")
    return 0


def _run_suggest(args, store: FitnessStore) -> int:
    result = store.suggest(exercise=args.exercise)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return 0

    exercise = result["exercise"]
    print(f"種目: {exercise['name']} ({exercise['muscle_group'] or '部位未設定'})")
    basis = result["basis"]
    if basis is None:
        print("履歴なし")
    else:
        rpe = "-" if basis["rpe"] is None else f"{basis['rpe']:g}"
        print(
            f"前回: {basis['performed_on']} "
            f"{_fmt_weight(basis['weight_kg'], exercise['unit'])} x "
            f"{basis['reps']} @RPE{rpe}"
        )
    suggestion = result["suggestion"]
    print(
        f"目安: {_fmt_weight(suggestion['weight_kg'], exercise['unit'])} x "
        f"{suggestion['reps']} 回"
    )
    print(f"理由: {suggestion['reason']}")
    if result["history"]:
        print("履歴:")
        for item in result["history"]:
            sets = ", ".join(
                f"{_fmt_weight(s['weight_kg'], exercise['unit'])}x{s['reps']}"
                for s in item["sets"]
            )
            print(f"  {item['performed_on']}: {sets}")
    for warning in result["warnings"]:
        print(f"注意: {warning}")
    return 0
