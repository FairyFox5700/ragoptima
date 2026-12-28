"""Command line interface: ``ragoptima demo | serve | params | algorithms``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from ragoptima.cli_platform import register_platform_commands
from ragoptima.config.registry import default_registry
from ragoptima.demo import build_spec, default_world, demo_search_space, make_service
from ragoptima.optimization.engine import Algorithm
from ragoptima.optimization.search_space import ParamRange, SearchSpace

KEY_METRICS = ["answer_correctness", "faithfulness", "hallucination_rate", "recall@k",
               "context_precision", "citation_accuracy", "abstention_accuracy",
               "p95_latency_ms", "cost_per_query"]


def _fmt(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.4f}"


def _table(title: str, rows: dict[str, dict[str, float | None]]) -> str:
    names = list(rows)
    lines = [f"{title}", f"  {'metric':<22}" + "".join(f"{n:>14}" for n in names)]
    for m in KEY_METRICS:
        lines.append(f"  {m:<22}" + "".join(f"{_fmt(rows[n].get(m)):>14}" for n in names))
    return "\n".join(lines)


def _space_from_args(args: argparse.Namespace) -> SearchSpace:
    space = demo_search_space()
    if args.only_params:
        keep = {p.strip() for p in args.only_params.split(",")}
        space = SearchSpace(parameters={k: v for k, v in space.parameters.items() if k in keep},
                            grid_points=space.grid_points)
    if args.top_k_range:
        lo, hi = (int(x) for x in args.top_k_range.split(":"))
        params = dict(space.parameters)
        params["top_k"] = ParamRange(minimum=lo, maximum=hi)
        space = SearchSpace(parameters=params, grid_points=space.grid_points)
    return space


def cmd_demo(args: argparse.Namespace) -> int:
    if args.trials is not None and args.trials < 1:
        print("error: --trials must be >= 1 (optimization loops are always bounded)",
              file=sys.stderr)
        return 1
    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = (data_dir / "ragoptima.db").as_posix()
    world = default_world(args.world_seed)
    svc = make_service(world, f"sqlite:///{db_path}", data_dir)
    spec = build_spec(
        algorithm=Algorithm(args.algorithm), mode=args.mode, search_space=_space_from_args(args),
        max_trials=args.trials, max_seconds=args.max_seconds, max_cost=args.max_cost,
        patience=args.patience, seed=args.seed,
        max_consecutive_failures=args.max_failures)

    print("=" * 78)
    print("RAGOptima demo - legal document RAG optimization")
    print(f"*** {world.notice} ***")
    ds = world.dataset
    print(f"Dataset {ds.name} (hash {ds.content_hash[:12]}): {len(ds.cases)} cases -> "
          + ", ".join(f"{k}={len(v)}" for k, v in ds.partitions.items())
          + "  (holdout is untouched until the final validation)")
    print(f"Algorithm: {spec.algorithm.value} | budget: "
          f"{spec.budget.model_dump(exclude_none=True)} | seed={spec.seed}")
    print(f"Strategy: {spec.objectives.explanation}")
    print("=" * 78)

    def on_trial(ev: dict[str, Any]) -> None:
        if args.quiet:
            return
        if ev["state"] == "failed":
            print(f"  trial {ev['number']:>3}  FAILED  {ev.get('error')}")
        else:
            tag = "cached" if ev.get("cached") else "run   "
            c = ev["config"]
            print(f"  trial {ev['number']:>3}  {tag}  score={ev['score']:.4f}  "
                  f"chunk={c['chunk_size']}/{c['chunk_overlap']} {c['chunking_strategy']} "
                  f"{c['retrieval_strategy']} k={c['top_k']} rerank={c['reranker_enabled']} "
                  f"prompt={c['system_prompt_version']}")

    print("Running baseline + optimization on the TRAIN partition ...")
    res = svc.run_optimization(spec, on_trial=on_trial)
    report = svc.report(res.study_id)

    print()
    print(_table("BASELINE vs OPTIMIZED (train partition = what the optimizer saw)",
                 {"baseline": report["baseline"] or {},
                  "winner(val)": (report["winner"] or {}).get("validation") or {}}))
    print()
    if res.winner_config is None:
        print("RESULT: no feasible candidate was found; nothing to export.")
        print(f"study {res.study_id} stopped: {res.stop_reason}")
        return 2
    print(f"Search: {res.n_trials} trials, stop reason = {res.stop_reason}, "
          f"cost spent = {res.total_search_cost:.4f} (simulated currency units)")
    print(f"Score (scalar, normalized): baseline {res.baseline_score:.4f} -> best {res.best_score:.4f} "
          f"(train improvement {res.improvement:+.4f})")
    print()
    print("Best configuration (changed parameters only):")
    for k, d in (report["config_diff"] or {}).items():
        print(f"  {k:<26} {d['baseline']!r} -> {d['candidate']!r}")
    if report["holdout"]:
        print()
        print(_table("HOLDOUT (untouched during search/selection; evaluated once)",
                     {"baseline": report["holdout"]["baseline"],
                      "winner": report["holdout"]["winner"]}))
        print()
        print("Paired comparison on holdout (bootstrap 95% CI):")
        for m, c in (report["comparison"] or {}).items():
            if m in KEY_METRICS:
                flag = "significant" if c["significant"] else "not significant"
                print(f"  {m:<22} delta={c['delta']:+.4f}  CI[{c['ci_low']:+.4f}, "
                      f"{c['ci_high']:+.4f}]  n={c['n_pairs']}  {flag}")
        print()
        print("Regression check:", report["regressions"]["summary"])
        print(f"Holdout scalar-score improvement: {res.holdout_improvement:+.4f}")
    print()
    exp = svc.export_configuration(res.study_id, fmt="yaml", approved_by="cli-demo-user")
    print("Export (YAML) - " + exp["notice"])
    print(exp["content"])
    print(f"Persisted to {db_path} (study {res.study_id}).")
    print("Limitations: " + " | ".join(report["limitations"][:3]))

    if args.json_out:
        payload = res.model_dump(mode="json")
        payload.update({"holdout": report["holdout"], "comparison": report["comparison"],
                        "regressions": report["regressions"], "report": report})
        Path(args.json_out).write_text(json.dumps(payload, indent=2, default=str))
    improved = (res.improvement or 0) > 0
    if not improved:
        print("RESULT: no improvement over the baseline was found.")
        return 2
    verdict = (report.get("verdict") or {})
    print("RESULT: " + (verdict.get("text") or "improvement on train/validation; no holdout verdict."))
    return 0


def _print_analysis(kind: str, result: dict[str, Any]) -> None:
    print(f"\n== {kind} ==")
    for w in result.get("warnings", []):
        print(f"  warning: {w}")
    if kind == "importance":
        for p in result["parameters"]:
            print(f"  #{p['rank']:<2} {p['param']:<26} variance explained {p['effect']:6.1%}  "
                  f"perm {p['permutation_importance'] or 0:5.2f}  p_adj={p['p_adjusted']:.3f}  "
                  f"confidence={p['confidence']}")
    elif kind == "recommendations":
        for r in result["recommendations"]:
            ev = r["evidence"]
            print(f"  [{r['confidence']:<6}] {r['kind']}: {r['title']}")
            print(f"           {r['statement']}")
            print(f"           supporting trials: {ev['supporting_trial_ids'][:8]}"
                  f"{' ...' if ev['n_supporting'] > 8 else ''}  (n={ev['n_supporting']})")
        print(f"  {result['disclaimer']}")
    elif kind == "tradeoffs":
        print(f"  {result['explanation'] or 'insufficient data'}")
    elif kind == "interactions":
        for p in result["pairs"][:5]:
            print(f"  {p['param_a']} x {p['param_b']}: share {p['interaction_share']:.1%} "
                  f"p_adj={p['p_adjusted']:.3f} confidence={p['confidence']}")
    elif kind == "correlations":
        for t in result["tradeoffs"][:5]:
            print(f"  {t}")
        for c in [c for c in result["param_metric"] if c["significant"]][:8]:
            print(f"  {c['interpretation']}")
    elif kind == "sensitivity":
        for p in result["parameters"][:8]:
            print(f"  {p['param']:<26} trend={p['trend']:<14} effect range {p['effect_range']:.4f} "
                  f"best={p['best_level']}")


def cmd_analyze(args: argparse.Namespace) -> int:
    from ragoptima.analytics.study_analytics import ANALYSIS_KINDS

    db_path = Path(args.data_dir) / "ragoptima.db"
    if not db_path.exists():
        raise ValueError(f"no database at {db_path}; run `ragoptima demo` first")
    svc = make_service(default_world(args.world_seed), f"sqlite:///{db_path.as_posix()}",
                       args.data_dir)
    study_id = args.study_id
    if study_id == "latest":
        studies = svc.repo.list_studies()
        if not studies:
            raise ValueError("the database contains no studies")
        study_id = studies[-1]["id"]
    kinds = list(ANALYSIS_KINDS) if args.kind == "all" else [args.kind]
    out: dict[str, Any] = {}
    print(f"Analytics for study {study_id} (train-partition trials only; associations, not "
          "causal effects)")
    try:
        for kind in kinds:
            res = svc.analyze(study_id, kind, seed=args.seed)
            out[kind] = res
            _print_analysis(kind, res["result"])
    except KeyError:
        raise ValueError(f"study {study_id!r} not found") from None
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(out, indent=2, default=str))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from ragoptima.api.app import Settings, create_app

    Path(args.data_dir).mkdir(parents=True, exist_ok=True)
    from ragoptima.cli_platform import default_database_url
    from ragoptima.observability.logs import configure_logging
    from ragoptima.settings import PlatformSettings

    platform = PlatformSettings.from_env()
    configure_logging(platform.log_level, platform.log_json, platform.redact_pii)
    app = create_app(Settings(
        database_url=args.database_url or default_database_url(args.data_dir),
        data_dir=args.data_dir, world_seed=args.world_seed,
        api_key=args.api_key or os.environ.get("RAGOPTIMA_API_KEY"), platform=platform,
        egress_allow_private_networks=args.egress_allow_private,
        egress_allow_insecure_http=args.egress_allow_http,
        egress_allowed_hosts=args.egress_allowed_host or [],
        egress_trusted_internal_hosts=args.egress_trusted_host or []))
    uvicorn.run(app, host=args.host, port=args.port, log_config=None)
    return 0


def cmd_params(_: argparse.Namespace) -> int:
    reg = default_registry()
    print(f"{'id':<26}{'category':<20}{'type':<12}{'default':<12}{'range/choices':<40}re-index")
    for p in reg.parameters:
        rng = (str(list(p.choices)) if p.choices else
               f"[{p.minimum}, {p.maximum}] step {p.step}" if p.type in ("int", "float") else "bool")
        print(f"{p.id:<26}{p.category:<20}{p.type:<12}{p.default!s:<12}{rng:<40}"
              f"{'yes' if p.requires_reindex else 'no'}")
    return 0


def cmd_algorithms(_: argparse.Namespace) -> int:
    for a, d in [("random", "random search (baseline benchmark)"),
                 ("grid", "grid search with explosion guard"),
                 ("tpe", "Optuna TPE (Bayesian), single scalar objective"),
                 ("nsga2", "Optuna NSGA-II, true multi-objective Pareto search")]:
        print(f"{a:<8}{d}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ragoptima", description="RAGOptima CLI")
    sub = p.add_subparsers(dest="command", required=True)
    d = sub.add_parser("demo", help="run the end-to-end simulated legal-RAG optimization demo")
    d.add_argument("--algorithm", default="tpe", choices=[a.value for a in Algorithm])
    d.add_argument("--mode", default="quality_first",
                   choices=["quality_first", "cost_efficiency", "balanced"])
    d.add_argument("--trials", type=int, default=30)
    d.add_argument("--max-seconds", type=float, default=None)
    d.add_argument("--max-cost", type=float, default=None)
    d.add_argument("--patience", type=int, default=None)
    d.add_argument("--max-failures", type=int, default=None,
                   help="stop after this many consecutive failed trials (circuit breaker)")
    d.add_argument("--seed", type=int, default=0)
    d.add_argument("--world-seed", type=int, default=7)
    d.add_argument("--data-dir", default="./data")
    d.add_argument("--json-out", default=None)
    d.add_argument("--only-params", default=None, help="comma list restricting the search space")
    d.add_argument("--top-k-range", default=None, help="min:max override for top_k")
    d.add_argument("--quiet", action="store_true")
    d.set_defaults(func=cmd_demo)
    s = sub.add_parser("serve", help="start the FastAPI server")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--data-dir", default=os.environ.get("RAGOPTIMA_DATA_DIR", "./data"))
    s.add_argument("--database-url", default=None)
    s.add_argument("--world-seed", type=int, default=7)
    s.add_argument("--api-key", default=None)
    s.add_argument("--egress-allow-private", action="store_true",
                   help="let connectors reach private/loopback addresses (link-local and cloud "
                        "metadata stay blocked); off by default")
    s.add_argument("--egress-allow-http", action="store_true",
                   help="let connectors use plain http (default: https only)")
    s.add_argument("--egress-allowed-host", action="append", default=None, metavar="HOST",
                   help="connector host allow-list entry (repeatable, '*.example.com' allowed)")
    s.add_argument("--egress-trusted-host", action="append", default=None, metavar="HOST",
                   help="host exempt from the private-address check only (repeatable)")
    s.set_defaults(func=cmd_serve)
    a = sub.add_parser("analyze", help="importance/sensitivity/recommendations for a stored study")
    a.add_argument("study_id", help="study id, or 'latest'")
    a.add_argument("--kind", default="recommendations",
                   choices=["all", "importance", "sensitivity", "correlations", "interactions",
                            "tradeoffs", "recommendations"])
    a.add_argument("--seed", type=int, default=0)
    a.add_argument("--world-seed", type=int, default=7)
    a.add_argument("--data-dir", default="./data")
    a.add_argument("--json-out", default=None)
    a.set_defaults(func=cmd_analyze)
    sub.add_parser("params", help="list tunable parameters").set_defaults(func=cmd_params)
    sub.add_parser("algorithms", help="list algorithms").set_defaults(func=cmd_algorithms)
    register_platform_commands(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
