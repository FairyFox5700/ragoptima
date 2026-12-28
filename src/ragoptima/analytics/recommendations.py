"""Grounded, deterministic, non-causal recommendations from trial data.

Design rules (each enforced in code and tested):

* **Grounded** - every recommendation carries the trial ids that support it (and the ones it was
  compared with). :func:`validate_grounding` rejects a recommendation with no supporting trial or
  with ids that do not exist.
* **No causal claims** - text is written as *association within the sampled trials*; the
  :func:`check_non_causal` linter rejects causal phrasing ("improves", "because", "leads to"...)
  at model construction, and every recommendation is flagged ``causal_claim = False``.
  Suggested actions are phrased as hypotheses to test in a follow-up study.
* **Train data only** - built on the guarded :class:`~ragoptima.analytics.trial_table.TrialTable`,
  which refuses holdout rows. Nothing here feeds back into an optimizer.
* **Honest about weak data** - too few trials yields only a "collect more data" recommendation;
  below the recommended sample size nothing is rated above ``low`` confidence.
* **Deterministic** - rule-based, seeded bootstrap/permutation procedures, stable ordering and ids.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, NamedTuple

import numpy as np
from pydantic import BaseModel, Field, field_validator, model_validator

from ragoptima.analytics import stats
from ragoptima.analytics.comparison import config_diff
from ragoptima.analytics.importance import DEFAULT_MIN_SAMPLES, parameter_importance
from ragoptima.analytics.interactions import interaction_analysis
from ragoptima.analytics.sensitivity import sensitivity_analysis
from ragoptima.analytics.tradeoffs import analyze_tradeoffs
from ragoptima.analytics.trial_table import HoldoutLeakageError, TrialTable, build_trial_table
from ragoptima.config.registry import ConfigurationRegistry
from ragoptima.optimization.objectives import ObjectiveSet
from ragoptima.optimization.search_space import SearchSpace

MIN_REC_TRIALS = 12  # below this only "collect more data" is produced
MIN_LEVEL_N = 5
MAX_IDS = 25
DISCLAIMER = (
    "Recommendations summarize associations observed in train-partition trials. They are "
    "hypotheses to test in a follow-up study, not causal claims, and none of them has been "
    "validated on holdout data.")

Kind = Literal["best_configuration", "tradeoff", "parameter_value", "numeric_trend",
               "numeric_region", "interaction", "expand_range", "failure_pattern",
               "infeasibility_pattern", "no_detectable_effect", "collect_more_data"]
Confidence = Literal["low", "medium", "high"]
_CONF_RANK = {"low": 0, "medium": 1, "high": 2}
_PRIORITY: dict[str, int] = {
    "best_configuration": 0, "tradeoff": 1, "parameter_value": 2, "numeric_trend": 2,
    "numeric_region": 2, "interaction": 2, "expand_range": 3, "failure_pattern": 4,
    "infeasibility_pattern": 4, "no_detectable_effect": 5, "collect_more_data": 6}

_CAUSAL = [
    r"\bcaus(?:e|es|ed|ing)\b", r"\bbecause\b", r"\bdue to\b", r"\bleads? to\b", r"\bled to\b",
    r"\bresults? in\b", r"\bresulted in\b", r"\bdrives?\b", r"\bdriven by\b", r"\bdrove\b",
    r"\bresponsible for\b", r"\bimprov(?:e|es|ed|ing)\b", r"\b(?:boosts?|enhances?|ensures?)\b",
    r"\bguarantees?\b", r"\bproves?\b", r"\bproven\b",
    r"\b(?:increases|decreases|reduces|raises|lowers)\b",
    r"\bwill (?:increase|improve|reduce|decrease|raise|lower|boost|help)\b",
    r"\bthe (?:effect|impact) of\b", r"\bmakes? (?:it|the|results?)\b"]
_CAUSAL_RE = re.compile("|".join(_CAUSAL), re.IGNORECASE)


def check_non_causal(text: str) -> list[str]:
    """Phrases in ``text`` that assert or imply causation (empty list means clean)."""
    return [m.group(0) for m in _CAUSAL_RE.finditer(text)]


class Evidence(BaseModel):
    supporting_trial_ids: list[int] = Field(default_factory=list)
    comparison_trial_ids: list[int] = Field(default_factory=list)
    n_supporting: int = 0
    n_comparison: int = 0
    truncated: bool = False  # id lists are capped; n_* hold the full counts
    param: str | None = None
    param_b: str | None = None
    params: list[str] = Field(default_factory=list)
    level: Any = None
    metric: str | None = None
    statistic: str = ""
    effect: float | None = None
    ci: tuple[float, float] | None = None
    p_value: float | None = None


class Recommendation(BaseModel):
    id: str
    kind: Kind
    title: str
    statement: str
    suggested_action: str
    confidence: Confidence
    evidence: Evidence
    caveats: list[str] = Field(default_factory=list)
    causal_claim: Literal[False] = False

    @model_validator(mode="after")
    def _no_causal_language(self) -> Recommendation:
        for name in ("title", "statement", "suggested_action"):
            hits = check_non_causal(getattr(self, name))
            if hits:
                raise ValueError(f"causal language in {name}: {hits}; recommendations must "
                                 "describe associations only")
        return self

    @field_validator("evidence")
    @classmethod
    def _counts(cls, ev: Evidence) -> Evidence:
        ev.n_supporting = max(ev.n_supporting, len(ev.supporting_trial_ids))
        ev.n_comparison = max(ev.n_comparison, len(ev.comparison_trial_ids))
        return ev


class RecommendationReport(BaseModel):
    target: str
    n_trials: int
    n_failed_trials: int = 0
    insufficient_data: bool = False
    recommendations: list[Recommendation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    disclaimer: str = DISCLAIMER
    data_scope: str = "train-partition trials only"
    uses_holdout: Literal[False] = False
    sampling: str = "unknown"


def validate_grounding(report: RecommendationReport, valid_trial_ids: set[int]) -> None:
    """Raise ``ValueError`` unless every recommendation cites >= 1 existing supporting trial."""
    for r in report.recommendations:
        ev = r.evidence
        if not ev.supporting_trial_ids:
            raise ValueError(f"recommendation {r.id} ({r.kind}) has no supporting trial ids")
        cited = set(ev.supporting_trial_ids) | set(ev.comparison_trial_ids)
        unknown = sorted(cited - valid_trial_ids)
        if unknown:
            raise ValueError(f"recommendation {r.id} ({r.kind}) cites unknown trial ids {unknown}")


# ------------------------------------------------------------------------------ helpers
def _rid(kind: str, *parts: Any) -> str:
    return hashlib.sha256("|".join([kind, *map(str, parts)]).encode()).hexdigest()[:12]


def _cap(ids: Sequence[int]) -> tuple[list[int], bool]:
    ids = list(ids)
    return ids[:MAX_IDS], len(ids) > MAX_IDS


def _base_caveats(sampling: str, infeasible_included: bool) -> list[str]:
    cav = ["This is an association within the sampled train trials, not causal evidence: other "
           "parameters also varied between trials."]
    if sampling == "adaptive":
        cav.append("Trials came from an adaptive optimizer (TPE/NSGA-II), which samples "
                   "non-uniformly near promising regions; the association describes that region.")
    if infeasible_included:
        cav.append("Infeasible trials are included in the comparison.")
    return cav


def _conf(raw: Confidence, small: bool, adaptive: bool = False) -> Confidence:
    if small:
        return "low"
    if adaptive and raw == "high":
        return "medium"
    return raw


def _fisher_greater(e1: int, n1: int, e0: int, n0: int) -> float:
    """One-sided Fisher exact p-value: P(>= e1 events in group 1 | margins fixed)."""
    total_e, total = e1 + e0, n1 + n0
    denom = math.comb(total, n1)
    p = 0.0
    for k in range(e1, min(n1, total_e) + 1):
        if total_e - k <= n0:
            p += math.comb(total_e, k) * math.comb(total - total_e, n1 - k) / denom
    return min(1.0, p)


def _better(sign: float, lo: float, hi: float) -> bool:
    """CI of (group - rest) lies strictly on the favourable side."""
    return lo > 0 if sign > 0 else hi < 0


# ------------------------------------------------------------------------------ generators
def _best_configuration(table: TrialTable, base: Mapping[str, Any] | None,
                        baseline_score: float | None, small: bool,
                        registry: ConfigurationRegistry) -> Recommendation | None:
    feas = [i for i, f in enumerate(table.feasible) if f]
    if not feas:
        return None
    sign = 1.0 if table.higher_is_better else -1.0
    order = sorted(feas, key=lambda i: (-sign * table.y[i], table.trial_ids[i]))
    best = order[0]
    runners = order[1:4]
    bid = table.trial_ids[best]
    bits = [f"Trial {bid} had the best {table.target} among {len(feas)} feasible trials "
            f"({table.y[best]:.3f})."]
    if runners:
        bits.append("The next best were " + ", ".join(
            f"trial {table.trial_ids[i]} ({table.y[i]:.3f})" for i in runners) + ".")
    if baseline_score is not None:
        bits.append(f"The baseline scored {baseline_score:.3f} on the same train partition.")
    if base is not None:
        diff = config_diff(registry.normalize(base), registry.normalize(table.configs[best]))
        if diff:
            shown = list(diff.items())[:8]
            bits.append("Its configuration differs from the baseline in " + ", ".join(
                f"{k} ({v['baseline']} -> {v['candidate']})" for k, v in shown)
                + "; these differences are not isolated from each other.")
        else:
            bits.append("Its configuration equals the baseline.")
    return Recommendation(
        id=_rid("best_configuration", bid), kind="best_configuration",
        title=f"Trial {bid} scored best on the train partition",
        statement=" ".join(bits),
        suggested_action="Validate this configuration on the validation set and, once, on a "
                         "fresh holdout before adopting it; its train score is the maximum over "
                         "all trials and therefore optimistically biased.",
        confidence=_conf("medium", small),
        evidence=Evidence(supporting_trial_ids=[bid],
                          comparison_trial_ids=[table.trial_ids[i] for i in runners],
                          n_supporting=1, n_comparison=len(runners), metric=table.target,
                          statistic=f"best {table.target} among feasible trials",
                          effect=float(table.y[best] - table.y[runners[0]]) if runners else None),
        caveats=["Selected as the maximum over many trials (winner's curse): the train score "
                 "overstates what to expect on new data.",
                 "Association only: this describes which sampled trial scored highest, not why."])


def _parameter_value(table: TrialTable, imp: Any, small: bool, sampling: str, seed: int,
                     ) -> list[Recommendation]:
    out: list[Recommendation] = []
    sign = 1.0 if table.higher_is_better else -1.0
    ids = np.array(table.trial_ids)
    for p in imp.parameters:
        if p.kind != "categorical" or p.p_adjusted >= 0.05 or p.n_active < 20:
            continue
        codes = table.codes(p.param)
        groups = [(lv, str(lv), codes == i) for i, lv in enumerate(table.levels(p.param))
                  if int((codes == i).sum()) >= MIN_LEVEL_N]
        if len(groups) < 2:
            continue
        lv, label, mask = max(groups, key=lambda g: sign * float(table.y[g[2]].mean()))
        rest = table.active_mask(p.param) & ~mask
        if rest.sum() < MIN_LEVEL_N:
            continue
        lo, hi = stats.bootstrap_mean_diff_ci(table.y[mask], table.y[rest], seed=seed)
        diff = float(table.y[mask].mean() - table.y[rest].mean())
        if not _better(sign, lo, hi):
            continue
        raw: Confidence = ("high" if mask.sum() >= 30 and rest.sum() >= 30 and p.p_adjusted < 0.01
                           else "medium" if mask.sum() >= 10 and rest.sum() >= 10 else "low")
        order = np.argsort(-sign * table.y[mask], kind="stable")
        sup, trunc = _cap([int(t) for t in ids[mask][order]])
        comp, trunc2 = _cap([int(t) for t in ids[rest]])
        direction = "higher" if sign > 0 else "lower"
        out.append(Recommendation(
            id=_rid("parameter_value", p.param, label), kind="parameter_value",
            title=f"{p.param}={label} was associated with {direction} {table.target}",
            statement=(f"Among {int(mask.sum())} trials with {p.param}={label}, mean {table.target} "
                       f"was {table.y[mask].mean():.3f}, versus {table.y[rest].mean():.3f} among "
                       f"the {int(rest.sum())} trials with other values ({diff:+.3f}; 95% "
                       f"bootstrap CI [{lo:+.3f}, {hi:+.3f}]). Other parameters also varied "
                       "between these trials."),
            suggested_action=f"Consider fixing {p.param}={label} (or searching only around it) in "
                             "a follow-up study and re-validating on validation/holdout data.",
            confidence=_conf(raw, small, sampling == "adaptive"),
            evidence=Evidence(
                supporting_trial_ids=sup, comparison_trial_ids=comp,
                n_supporting=int(mask.sum()), n_comparison=int(rest.sum()),
                truncated=trunc or trunc2, param=p.param, level=lv, metric=table.target,
                statistic=f"difference in mean {table.target} (this level minus other values)",
                effect=diff, ci=(lo, hi), p_value=p.p_adjusted),
            caveats=_base_caveats(sampling, not all(table.feasible))))
    return out


def _numeric(table: TrialTable, imp: Any, sens: Any, small: bool, sampling: str, seed: int,
             ) -> list[Recommendation]:
    out: list[Recommendation] = []
    sign = 1.0 if table.higher_is_better else -1.0
    imp_by = {p.param: p for p in imp.parameters}
    ids = np.array(table.trial_ids)
    for s in sens.parameters:
        p = imp_by.get(s.param)
        if s.kind != "numeric" or p is None or p.p_adjusted >= 0.05 or s.n_active < 20 \
                or len(s.profile) < 2:
            continue
        mask = table.active_mask(s.param)
        x = table.numeric(s.param)
        adaptive = sampling == "adaptive"
        if s.trend in ("increasing", "decreasing") and s.spearman is not None:
            ci = stats.spearman_ci(s.spearman, s.n_active)
            hi_dir = "higher" if (s.spearman > 0) == (sign > 0) else "lower"
            larger = "larger" if s.spearman > 0 else "smaller"
            favourable_high_end = (s.trend == "increasing") == (sign > 0)
            best_bin = s.profile[-1] if favourable_high_end else s.profile[0]
            worst_bin = s.profile[0] if favourable_high_end else s.profile[-1]
            raw: Confidence = "high" if s.n_active >= 100 and p.p_adjusted < 0.01 else "medium"
            sup, t1 = _cap(best_bin.trial_ids)
            comp, t2 = _cap(worst_bin.trial_ids)
            out.append(Recommendation(
                id=_rid("numeric_trend", s.param, s.trend), kind="numeric_trend",
                title=f"{larger.capitalize()} {s.param} was associated with {hi_dir} {table.target}",
                statement=(f"Trials with {larger} {s.param} tended to have {hi_dir} {table.target} "
                           f"(Spearman rho={s.spearman:+.2f}, 95% CI [{ci[0]:+.2f}, {ci[1]:+.2f}], "
                           f"n={s.n_active}). The best-scoring range ({best_bin.label}, "
                           f"n={best_bin.n}, mean {best_bin.mean:.3f}) is compared with "
                           f"{worst_bin.label} (n={worst_bin.n}, mean {worst_bin.mean:.3f})."),
                suggested_action=f"Consider concentrating a follow-up search on {best_bin.label} "
                                 f"for {s.param}, and check whether the association persists "
                                 "outside the sampled range.",
                confidence=_conf(raw, small, adaptive),
                evidence=Evidence(
                    supporting_trial_ids=sup, comparison_trial_ids=comp,
                    n_supporting=best_bin.n, n_comparison=worst_bin.n, truncated=t1 or t2,
                    param=s.param, level=best_bin.label, metric=table.target,
                    statistic="Spearman rank correlation (value vs target)", effect=s.spearman,
                    ci=ci, p_value=s.spearman_p_adjusted),
                caveats=_base_caveats(sampling, not all(table.feasible))))
        elif s.trend == "non_monotonic":
            best = max(s.profile, key=lambda pt: sign * pt.mean)
            if best.n < 8 or best.low is None or best.high is None:
                continue
            inside = mask & (x >= best.low) & (x <= best.high)
            rest = mask & ~inside
            if rest.sum() < 8:
                continue
            lo, hi = stats.bootstrap_mean_diff_ci(table.y[inside], table.y[rest], seed=seed + 7)
            diff = float(table.y[inside].mean() - table.y[rest].mean())
            if not _better(sign, lo, hi):
                continue
            order = np.argsort(-sign * table.y[inside], kind="stable")
            sup, t1 = _cap([int(t) for t in ids[inside][order]])
            comp, t2 = _cap([int(t) for t in ids[rest]])
            out.append(Recommendation(
                id=_rid("numeric_region", s.param, best.label), kind="numeric_region",
                title=f"{s.param} in {best.label} was associated with "
                      f"{'higher' if sign > 0 else 'lower'} {table.target}",
                statement=(f"Trials with {s.param} in {best.label} (n={int(inside.sum())}) had mean "
                           f"{table.target} {table.y[inside].mean():.3f}, versus "
                           f"{table.y[rest].mean():.3f} for the other {int(rest.sum())} trials "
                           f"({diff:+.3f}; 95% bootstrap CI [{lo:+.3f}, {hi:+.3f}]). The pattern "
                           "is not monotone in this parameter."),
                suggested_action=f"Consider narrowing the search range of {s.param} to around "
                                 f"{best.label} in a follow-up study and re-validating.",
                confidence=_conf("medium" if inside.sum() >= 15 else "low", small, adaptive),
                evidence=Evidence(
                    supporting_trial_ids=sup, comparison_trial_ids=comp,
                    n_supporting=int(inside.sum()), n_comparison=int(rest.sum()),
                    truncated=t1 or t2, param=s.param, level=best.label, metric=table.target,
                    statistic=f"difference in mean {table.target} (range minus rest)",
                    effect=diff, ci=(lo, hi), p_value=p.p_adjusted),
                caveats=_base_caveats(sampling, not all(table.feasible))))
    return out


def _expand_range(table: TrialTable, registry: ConfigurationRegistry, space: SearchSpace | None,
                  small: bool, sampling: str) -> list[Recommendation]:
    if space is None:
        return []
    feas = [i for i, f in enumerate(table.feasible) if f]
    if len(feas) < 10:
        return []
    sign = 1.0 if table.higher_is_better else -1.0
    k = min(10, max(3, len(feas) // 10))
    top = sorted(feas, key=lambda i: (-sign * table.y[i], table.trial_ids[i]))[:k]
    out: list[Recommendation] = []
    for pid in space.parameters:
        if pid not in table.columns or table.kind(pid) != "numeric":
            continue
        dom = space.domain(registry, pid)
        reg = registry.get(pid)
        if dom.low is None or dom.high is None or reg.minimum is None or reg.maximum is None \
                or dom.high <= dom.low:
            continue
        vals = table.numeric(pid)
        width = dom.high - dom.low
        for side, bound, can_widen in (("upper", dom.high, dom.high < reg.maximum),
                                       ("lower", dom.low, dom.low > reg.minimum)):
            if not can_widen:
                continue
            near = [i for i in top if not np.isnan(vals[i]) and (
                vals[i] >= dom.high - 0.1 * width if side == "upper"
                else vals[i] <= dom.low + 0.1 * width)]
            if len(near) < max(3, math.ceil(0.7 * k)):
                continue
            ids, trunc = _cap([table.trial_ids[i] for i in near])
            limit = reg.maximum if side == "upper" else reg.minimum
            out.append(Recommendation(
                id=_rid("expand_range", pid, side), kind="expand_range",
                title=f"Best trials sit at the {side} bound of {pid}",
                statement=(f"{len(near)} of the top {k} feasible trials have {pid} within the "
                           f"{'top' if side == 'upper' else 'bottom'} tenth of the searched range "
                           f"({side} bound {bound:g}). The registry allows values up to {limit:g}, "
                           f"but nothing beyond {bound:g} was tested, so behaviour there is "
                           "unknown."),
                suggested_action=f"Consider widening the {side} end of the {pid} range in a "
                                 "follow-up study to find out whether the trend continues.",
                confidence=_conf("medium" if len(near) >= 5 else "low", small,
                                 sampling == "adaptive"),
                evidence=Evidence(supporting_trial_ids=ids, n_supporting=len(near), truncated=trunc,
                                  param=pid, level=bound, metric=table.target,
                                  statistic=f"top-{k} trials at the {side} bound"),
                caveats=_base_caveats(sampling, False) + [
                    "Adaptive samplers concentrate near the incumbent best, so clustering at a "
                    "bound can partly reflect where the search spent its budget."]))
    return out


def _interactions(table: TrialTable, inter: Any, small: bool, sampling: str, seed: int,
                  ) -> list[Recommendation]:
    out: list[Recommendation] = []
    sign = 1.0 if table.higher_is_better else -1.0
    ids = np.array(table.trial_ids)
    good = [p for p in inter.pairs if p.significant and p.confidence in ("medium", "high")
            and p.interaction_share >= 0.05][:2]
    for pr in good:
        mask = table.active_mask(pr.param_a) & table.active_mask(pr.param_b)
        in_cell = np.isin(ids, pr.best_cell.trial_ids)
        rest = mask & ~in_cell
        if in_cell.sum() == 0 or rest.sum() < MIN_LEVEL_N:
            continue
        lo, hi = stats.bootstrap_mean_diff_ci(table.y[in_cell], table.y[rest], seed=seed + 11)
        diff = float(table.y[in_cell].mean() - table.y[rest].mean())
        order = np.argsort(-sign * table.y[in_cell], kind="stable")
        sup, t1 = _cap([int(t) for t in ids[in_cell][order]])
        comp, t2 = _cap([int(t) for t in ids[rest]])
        cell = pr.best_cell
        out.append(Recommendation(
            id=_rid("interaction", pr.param_a, pr.param_b, cell.a_label, cell.b_label),
            kind="interaction",
            title=f"{pr.param_a} and {pr.param_b} show a joint association with {table.target}",
            statement=(f"Trials with {pr.param_a}={cell.a_label} and {pr.param_b}={cell.b_label} "
                       f"(n={cell.n}) had mean {table.target} {cell.mean:.3f}, versus "
                       f"{table.y[rest].mean():.3f} for the other {int(rest.sum())} trials "
                       f"({diff:+.3f}; 95% bootstrap CI [{lo:+.3f}, {hi:+.3f}]). The pair "
                       f"accounts for about {pr.interaction_share:.0%} of target variance beyond "
                       f"additive main effects (permutation p={pr.p_value:.3g}, Holm-adjusted "
                       f"{pr.p_adjusted:.3g})."),
            suggested_action=f"Consider treating {pr.param_a} and {pr.param_b} jointly in a "
                             "follow-up study (do not tune either in isolation) and re-validate.",
            confidence=_conf("high" if pr.confidence == "high" else "medium", small,
                             sampling == "adaptive"),
            evidence=Evidence(
                supporting_trial_ids=sup, comparison_trial_ids=comp,
                n_supporting=int(in_cell.sum()), n_comparison=int(rest.sum()),
                truncated=t1 or t2, param=pr.param_a, param_b=pr.param_b,
                level=f"{cell.a_label} & {cell.b_label}", metric=table.target,
                statistic=f"difference in mean {table.target} (best combination minus the rest)",
                effect=diff, ci=(lo, hi), p_value=pr.p_adjusted),
            caveats=_base_caveats(sampling, not all(table.feasible)) + [
                "Only pairwise interactions were examined; the best combination is a single cell "
                "of the pair and other cells may also be good."]))
    return out


def _tradeoff(table: TrialTable, objectives: ObjectiveSet, small: bool) -> Recommendation | None:
    rep = analyze_tradeoffs(table, objectives)
    if rep.insufficient_data or len(rep.front) < 2 or rep.knee_trial_id is None:
        return None
    sup_ids = list(dict.fromkeys([rep.knee_trial_id, *rep.extremes.values()]))
    knee = next(p for p in rep.front if p.trial_id == rep.knee_trial_id)
    vals = ", ".join(f"{m}={v:.4g}" for m, v in knee.values.items())
    return Recommendation(
        id=_rid("tradeoff", rep.knee_trial_id), kind="tradeoff",
        title="The sampled trials show a trade-off between objectives",
        statement=rep.explanation + f" The knee trial {rep.knee_trial_id} had {vals}.",
        suggested_action="Choose among the front points according to the relative importance of "
                         "the objectives, then validate the chosen configuration on held-out data.",
        confidence=_conf("medium", small),
        evidence=Evidence(supporting_trial_ids=sup_ids, n_supporting=len(sup_ids),
                          comparison_trial_ids=[p.trial_id for p in rep.front
                                                if p.trial_id not in sup_ids][:MAX_IDS],
                          statistic="non-dominated feasible trials (Pareto front)"),
        caveats=list(rep.caveats))


def _no_effect(table: TrialTable, imp: Any, inter: Any, small: bool, sampling: str,
               ) -> Recommendation | None:
    interacting = {p for pr in inter.pairs if pr.significant for p in (pr.param_a, pr.param_b)}
    quiet = [p for p in imp.parameters if p.n_active >= 30 and p.p_adjusted > 0.2
             and p.effect < 0.02 and p.param not in interacting]
    if not quiet or imp.insufficient_data:
        return None
    names = [p.param for p in quiet]
    r2 = imp.surrogate_oob_r2
    raw: Confidence = "medium" if (table.n >= 60 and r2 is not None and r2 >= 0.3 and all(
        (p.permutation_importance or 0.0) < 0.02 for p in quiet)) else "low"
    sup, trunc = _cap(table.trial_ids)
    return Recommendation(
        id=_rid("no_detectable_effect", *names), kind="no_detectable_effect",
        title=f"No association with {table.target} detected for {len(names)} parameter(s)",
        statement=(f"No association with {table.target} could be detected for "
                   f"{', '.join(names)}: each explained under 2% of target variance and was not "
                   "distinguishable from noise after multiple-comparison correction "
                   f"(n={table.n} trials)."),
        suggested_action="Consider holding these parameters at their baseline values in a "
                         "follow-up study to shrink the search space.",
        confidence=_conf(raw, small, sampling == "adaptive"),
        evidence=Evidence(supporting_trial_ids=sup, n_supporting=table.n, truncated=trunc,
                          params=names, metric=table.target,
                          statistic="bias-corrected variance explained (omega^2) and Holm-adjusted "
                                    "permutation p-value"),
        caveats=_base_caveats(sampling, False) + [
            "Absence of a detected association is not evidence of absence: weak effects, effects "
            "confined to ranges that were not sampled, or interactions can remain hidden."])


class _Cand(NamedTuple):
    p: float
    param: str
    level: Any
    label: str
    event_ids: list[int]
    other_ids: list[int]
    e1: int
    n1: int
    e0: int
    n0: int


def _pattern_recs(kind: Literal["failure_pattern", "infeasibility_pattern"], table: TrialTable,
                  registry: ConfigurationRegistry, events: Sequence[tuple[int, dict[str, Any]]],
                  non_events: Sequence[tuple[int, dict[str, Any]]], small: bool, sampling: str,
                  ) -> list[Recommendation]:
    """Which parameter levels are over-represented among failed / infeasible trials."""
    if len(events) < 3 or len(non_events) < 5:
        return []
    verb, plural = (("failed", "failed") if kind == "failure_pattern"
                    else ("violated the constraints", "infeasible"))
    rows = [(i, registry.normalize(c), True) for i, c in events] + [
        (i, registry.normalize(c), False) for i, c in non_events]
    cands: list[_Cand] = []
    for pid in table.varied_params:
        p = registry.get(pid)
        vals = [(i, cfg[pid], ev) for i, cfg, ev in rows if registry.is_active(pid, cfg)]
        if len(vals) < 8:
            continue
        groups: list[tuple[Any, str, list[int]]] = []
        if p.type in ("bool", "categorical") or len({v for _, v, _ in vals}) <= 6:
            for lv in sorted({v for _, v, _ in vals}, key=lambda v: (str(type(v)), v)):
                groups.append((lv, f"={lv}", [k for k, (_i, v, _e) in enumerate(vals) if v == lv]))
        else:
            arr = np.array([float(v) for _, v, _ in vals])
            bins = stats.quantile_bins(arr, 3)
            for bi in sorted(set(bins.tolist())):
                sel = np.where(bins == bi)[0]
                lo, hi = arr[sel].min(), arr[sel].max()
                groups.append((f"[{lo:g}, {hi:g}]", f"in [{lo:g}, {hi:g}]", [int(k) for k in sel]))
        for lv, label, idx in groups:
            sel_set = set(idx)
            e1 = sum(1 for k in sel_set if vals[k][2])
            n1 = len(sel_set)
            e0 = sum(1 for k, v in enumerate(vals) if k not in sel_set and v[2])
            n0 = len(vals) - n1
            if e1 < 3 or n0 == 0 or e1 / n1 < max(0.2, 2 * e0 / n0):
                continue
            cands.append(_Cand(
                _fisher_greater(e1, n1, e0, n0), pid, lv, label,
                [vals[k][0] for k in idx if vals[k][2]],
                [vals[k][0] for k, v in enumerate(vals) if k not in sel_set and not v[2]],
                e1, n1, e0, n0))
    if not cands:
        return []
    adj = stats.holm([c.p for c in cands])
    best: dict[str, tuple[float, _Cand]] = {}
    for c, a in zip(cands, adj, strict=True):
        if a < 0.05 and (c.param not in best or a < best[c.param][0]):
            best[c.param] = (a, c)
    out: list[Recommendation] = []
    for pid, (a, c) in sorted(best.items()):
        sup, t1 = _cap(sorted(c.event_ids))
        comp, t2 = _cap(sorted(c.other_ids))
        sep = "" if c.label.startswith("=") else " "
        where = f"{pid}{sep}{c.label}" if c.label.startswith("=") else f"{pid} {c.label}"
        out.append(Recommendation(
            id=_rid(kind, pid, c.label), kind=kind,
            title=f"{plural.capitalize()} trials were concentrated at {where}",
            statement=(f"{len(c.event_ids)} of {len(events)} {plural} trials had {where}; overall "
                       f"{c.e1} of {c.n1} trials with {where} {verb}, versus {c.e0} of {c.n0} "
                       f"with other values (one-sided Fisher exact p={c.p:.2g}, Holm-adjusted "
                       f"{a:.2g}). These trials may also differ in other parameters."),
            suggested_action=f"Consider investigating how the application behaves with {where}, "
                             "or excluding that range from the search space.",
            confidence=_conf("medium" if c.e1 >= 5 else "low", small),
            evidence=Evidence(supporting_trial_ids=sup, comparison_trial_ids=comp,
                              n_supporting=len(c.event_ids), n_comparison=len(c.other_ids),
                              truncated=t1 or t2, param=pid, level=c.level,
                              statistic=f"{plural} trial enrichment (Fisher exact, one-sided)",
                              effect=c.e1 / c.n1 - c.e0 / c.n0, p_value=a),
            caveats=_base_caveats(sampling, False)))
    return out


# ------------------------------------------------------------------------------ entry point
def build_recommendations(
        trials: Sequence[Mapping[str, Any]], failed_trials: Sequence[Mapping[str, Any]],
        registry: ConfigurationRegistry, objectives: ObjectiveSet, *,
        space: SearchSpace | None = None, baseline_config: Mapping[str, Any] | None = None,
        baseline_score: float | None = None, seed: int = 0,
        min_samples: int = DEFAULT_MIN_SAMPLES, sampling: str = "unknown",
        target: str = "score") -> RecommendationReport:
    """``trials`` are repository trial rows (any state); ``failed_trials`` extra failed rows.
    Raises :class:`HoldoutLeakageError` if any row belongs to the holdout partition."""
    for t in failed_trials:
        if t.get("partition") == "holdout":
            raise HoldoutLeakageError(f"trial {t.get('number')} belongs to the holdout partition")
    table = build_trial_table(trials, registry, target=target)  # also refuses holdout rows
    bad_by_id = {int(t["number"]): dict(t["config"])
                 for t in [*trials, *failed_trials]
                 if t.get("state") in ("failed", "partial") and t.get("config")}
    rep = RecommendationReport(target=target, n_trials=table.n, n_failed_trials=len(bad_by_id),
                               sampling=sampling)
    if table.n == 0:
        rep.insufficient_data = True
        rep.warnings.append("No usable (complete, unique) trials: nothing to base a "
                            "recommendation on.")
        return rep
    small = table.n < min_samples
    if small:
        rep.warnings.append(f"{table.n} usable trials is below the recommended {min_samples}: no "
                            "recommendation is rated above 'low' confidence.")
    if sampling == "adaptive":
        rep.warnings.append("Trials came from an adaptive optimizer: associations describe the "
                            "region it explored, not the whole search space.")

    def collect_more(title: str, statement: str, action: str, caveat: str) -> Recommendation:
        sup, trunc = _cap(table.trial_ids)
        return Recommendation(
            id=_rid("collect_more_data", table.n), kind="collect_more_data", title=title,
            statement=statement, suggested_action=action, confidence="medium",
            evidence=Evidence(supporting_trial_ids=sup, n_supporting=table.n, truncated=trunc,
                              statistic="number of usable trials"),
            caveats=[caveat])

    recs: list[Recommendation] = []
    if table.n < MIN_REC_TRIALS:
        rep.insufficient_data = True
        rep.recommendations = [collect_more(
            "Too few trials to recommend parameter changes",
            f"Only {table.n} usable trials exist (at least {MIN_REC_TRIALS} are needed before "
            f"parameter-level patterns are examined, {min_samples} recommended). No "
            "parameter-level association is reported.",
            f"Run more trials (at least {min_samples}) before drawing conclusions about "
            "individual parameters.",
            "With so few trials any pattern is as likely to be noise as signal.")]
        validate_grounding(rep, set(table.trial_ids))
        return rep

    best = _best_configuration(table, baseline_config, baseline_score, small, registry)
    if best:
        recs.append(best)
    imp = parameter_importance(table, seed=seed, min_samples=min_samples, sampling=sampling)
    sens = sensitivity_analysis(table, seed=seed, min_samples=min_samples)
    inter = interaction_analysis(table, seed=seed, min_samples=min_samples)
    recs += _parameter_value(table, imp, small, sampling, seed)
    recs += _numeric(table, imp, sens, small, sampling, seed)
    recs += _interactions(table, inter, small, sampling, seed)
    recs += _expand_range(table, registry, space, small, sampling)
    if len(objectives.objectives) >= 2 and (tr := _tradeoff(table, objectives, small)):
        recs.append(tr)
    if ne := _no_effect(table, imp, inter, small, sampling):
        recs.append(ne)
    cfg_by_id = list(zip(table.trial_ids, table.configs, table.feasible, strict=True))
    recs += _pattern_recs("failure_pattern", table, registry, sorted(bad_by_id.items()),
                          [(t, c) for t, c, _f in cfg_by_id], small, sampling)
    recs += _pattern_recs("infeasibility_pattern", table, registry,
                          [(t, c) for t, c, f in cfg_by_id if not f],
                          [(t, c) for t, c, f in cfg_by_id if f], small, sampling)
    if small:
        recs.append(collect_more(
            "More trials are needed before trusting these patterns",
            f"Only {table.n} usable trials exist, below the recommended {min_samples}; every "
            "pattern above is rated 'low' confidence.",
            f"Run more trials (at least {min_samples}) and re-run this analysis.",
            "Small samples inflate apparent effects and hide real ones."))

    recs.sort(key=lambda r: (_PRIORITY[r.kind], -_CONF_RANK[r.confidence],
                             -abs(r.evidence.effect or 0.0), r.id))
    unique: dict[str, Recommendation] = {}
    for r in recs:
        unique.setdefault(r.id, r)
    rep.recommendations = list(unique.values())
    validate_grounding(rep, set(table.trial_ids) | set(bad_by_id))
    return rep
