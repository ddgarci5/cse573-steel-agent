"""System D pipeline: Parse -> Validate -> Plan -> Calculate -> Verify -> Report, as an explicit LangGraph graph (langgraph, see requirements.txt).

Nodes share one state dict. Only Parse and the optional summary in Report call the LLM; every structural number comes from steelagent via agent.calc.
Verify (agent/verify.py) re-derives the numbers independently; on a failed verification the graph goes back to Calculate at most MAX_RETRIES (2) times,
then abstains with the reason. A problem with a missing input or an out-of-scope member never reaches Calculate: it ends in Report with a specific question
or a scope message. Nothing is ever defaulted or clipped.

Public API
  build_graph(ask=None, prompt_version="v2", use_summary=False)   -> compiled LangGraph
  stream_pipeline(text=None, ask=None, case_input=None, ...)     -> yields (node_name, update) as each node completes (the Streamlit app uses this)
  run_pipeline(...)                                               -> final state (JSON-serialisable via to_jsonable)
  apply_answers(case_json, answers)                               -> new case dict with the user's answers merged in (re-run with case_input=...)
"""
import copy
import operator
import time
from typing import Annotated, Any, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from agent import extract as X
from agent.calc import calculate
from agent.checks import CONFIRMABLE_DEFAULTS, plan_checks, question_for
from agent import consistency
from agent.design_case import DesignCase, format_validation_error
from agent.report import add_summary, build_report, summary_messages
from agent.verify import check_report_numbers, check_summary_numbers, verify_calculation, verify_report

MAX_RETRIES = 2
NODES = ["parse", "validate", "plan", "calculate", "verify", "report"]


def _merge(a, b):
    return {**(a or {}), **(b or {})}


class State(TypedDict, total=False):
    # inputs
    input_text: Optional[str]
    case_input: Optional[dict]                 # a DesignCase dict: skips the LLM (user answers re-run, gold-case runs, replays)
    # parse
    case: Optional[DesignCase]
    case_json: Optional[dict]
    parse: dict
    parse_error: Optional[str]
    # validate / plan / calculate / verify / report
    validation: dict
    plan: list
    calc: dict
    verification: dict
    retries: int
    retry_pending: bool
    abstain_reason: Optional[str]
    report: dict
    summary: Optional[str]
    summary_note: Optional[str]
    status: str                                # valid | invalid_input | flagged | ask_user | answered | abstained
    outcome: Optional[str]
    timings: Annotated[dict, _merge]
    trace: Annotated[list, operator.add]


def _t(state, node, t0, **kw):
    return {"timings": {node: round(time.time() - t0, 3) + state.get("timings", {}).get(node, 0)}, **kw}


# ---------------------------------------------------------------------------------------------------------------- nodes
def make_nodes(ask=None, prompt_version="v2", use_summary=False):
    def parse(state):
        t0 = time.time()
        if state.get("case_input") is not None:
            try:
                case = DesignCase.model_validate(state["case_input"])
                return _t(state, "parse", t0, case=case, case_json=case.model_dump(mode="json"), parse={"status": "provided_case", "attempts": []}, parse_error=None,
                          trace=["parse: DesignCase supplied directly (no LLM call)"])
            except ValidationError as e:
                return _t(state, "parse", t0, case=None, case_json=state["case_input"], parse={"status": "invalid", "attempts": []}, parse_error=format_validation_error(e),
                          trace=["parse: supplied DesignCase failed validation"])
        if ask is None:
            raise RuntimeError("no LLM function and no case_input")
        res = X.extract(state["input_text"], "run", ask, version=prompt_version)
        attempts = [{"attempt": a["attempt"], "valid": a["valid"], "error": a["error"], "fenced": a["fenced"], "response": a["reply"]["response"],
                     "finish_reason": a["reply"].get("finish_reason"), "completion_tokens": a["reply"].get("completion_tokens"), "seconds": a["reply"].get("seconds")}
                    for a in res["attempts"]]
        case = res["case"]
        err = None if case else (attempts[-1]["error"] if attempts else "no response")
        raw = None
        if case is None:
            from agent.extract import parse_json_object
            raw = parse_json_object(attempts[-1]["response"])[0]
        return _t(state, "parse", t0, case=case, case_json=case.model_dump(mode="json") if case else raw,
                  parse={"status": res["status"], "attempts": attempts, "prompt_version": X.PROMPTS[prompt_version][0]}, parse_error=err,
                  trace=[f"parse: {res['status']} ({len(attempts)} LLM call(s))"])

    def validate(state):
        t0 = time.time()
        case = state.get("case")
        if case is None:
            return _t(state, "validate", t0, status="invalid_input", outcome="invalid_input",
                      validation={"ok": False, "errors": state.get("parse_error"), "flags": [], "missing": [], "questions": []},
                      trace=["validate: schema/range validation failed; nothing computed"])
        flags, missing = case.flags(), case.effective_missing_fields()
        questions = [{"field": n, "question": question_for(n), "confirmable_default": CONFIRMABLE_DEFAULTS.get(n)} for n in missing]
        # source-text consistency: the ORIGINAL text must not say ASD / service-level / unfactored while the case says LRFD with factored demands
        conflict, cues = (False, [])
        if not flags and state.get("input_text"):
            conflict, cues = consistency.needs_confirmation(state["input_text"], case.design_method, case.assumptions)
            if conflict:
                questions += consistency.questions_for(cues)
        status = "flagged" if flags else ("ask_user" if (missing or conflict) else "valid")
        return _t(state, "validate", t0, status=status, outcome=None if status == "valid" else status,
                  validation={"ok": status == "valid", "errors": None, "flags": flags, "missing": missing, "questions": questions,
                              "consistency": {"conflict": conflict, "cues": cues}},
                  trace=[f"validate: {status}" + (f" ({', '.join(f['code'] for f in flags)})" if flags else "") + (f" missing {missing}" if missing and not flags else "")
                         + (f" CONSISTENCY: text has {sorted({c['match'] for c in cues})} but the case says {case.design_method} with factored demands" if conflict else "")])

    def plan(state):
        t0 = time.time()
        p = plan_checks(state["case"])
        return _t(state, "plan", t0, plan=p, trace=[f"plan: {len(p)} limit state(s) required: {[x['id'] for x in p]}"])

    def calculate_node(state):
        t0 = time.time()
        calc = calculate(state["case"], state["plan"])
        return _t(state, "calculate", t0, calc=calc, trace=[f"calculate: {calc['status']} (attempt {state.get('retries', 0) + 1})"])

    def verify(state):
        t0 = time.time()
        case, plan_, calc = state["case"], state["plan"], state["calc"]
        ver = verify_calculation(case, plan_, calc)
        # V5 on a draft report: every number must trace to the inputs / Calculate output (the final report is checked again in Report)
        if ver["status"] == "verified":
            draft = build_report({**state, "status": "answered", "verification": ver})
            ver["checks"] += verify_report(draft["markdown"], None, [case.model_dump(mode="json"), case.effective_lengths(), calc], plan_)
            ver["failed"] = [c["id"] for c in ver["checks"] if not c["passed"]]
            ver["status"] = "failed" if ver["failed"] else "verified"
        retries = state.get("retries", 0)
        if ver["status"] == "failed":
            pending = retries < MAX_RETRIES
            return _t(state, "verify", t0, verification=ver, retries=retries + 1 if pending else retries, retry_pending=pending,
                      abstain_reason=None if pending else "verification failed after %d retries: %s" % (MAX_RETRIES, "; ".join(f"{c['id']}: {c['detail']}" for c in ver["checks"] if not c["passed"])),
                      trace=[f"verify: FAILED {ver['failed']}" + (" -> retry calculate" if pending else " -> abstain")])
        ok = ver["status"] in ("verified", "not_applicable")
        return _t(state, "verify", t0, verification=ver, retry_pending=False,
                  status="answered" if ver["status"] == "verified" else state["status"], outcome=("answered" if (calc.get("recommended") or calc["task"] == "check_given_section") else "no_section_passes") if ok else None,
                  trace=[f"verify: {ver['status']} ({len(ver['checks'])} checks)"])

    def abstain(state):
        return {"status": "abstained", "outcome": "abstained", "trace": ["abstain: " + (state.get("abstain_reason") or "")[:200]]}

    def report(state):
        t0 = time.time()
        rep = build_report(state)
        md, summary, note = rep["markdown"], None, None
        if state.get("status") == "answered":
            case, calc = state["case"], state["calc"]
            sources = [case.model_dump(mode="json"), case.effective_lengths(), calc]
            final = verify_report(md, None, sources, state["plan"])
            if not all(c["passed"] for c in final):          # belt and braces: the final text failed the number trace -> abstain, never ship it
                bad = [c for c in final if not c["passed"]]
                st = {**state, "status": "abstained", "abstain_reason": "final report failed the number trace: " + "; ".join(c["detail"] for c in bad)}
                return _t(state, "report", t0, status="abstained", outcome="abstained", abstain_reason=st["abstain_reason"], report=build_report(st), trace=["report: number trace failed -> abstained"])
            if use_summary and ask is not None:
                for attempt in (1, 2):                        # one retry, then no summary
                    try:
                        text = ask(summary_messages(md))["response"].strip()
                    except Exception as e:                    # LLM unavailable: the report stands without the summary
                        note = f"summary skipped: {type(e).__name__}"
                        break
                    bad = check_summary_numbers(text, md)
                    if not bad:
                        summary = text
                        md = add_summary(md, text)
                        break
                    note = f"summary dropped: numbers not in the report: {bad}"
        return _t(state, "report", t0, report={**rep, "markdown": md}, summary=summary, summary_note=note,
                  trace=[f"report: {state.get('status')}" + (", summary verified" if summary else (f", {note}" if note else ""))])

    return {"parse": parse, "validate": validate, "plan": plan, "calculate": calculate_node, "verify": verify, "abstain": abstain, "report": report}


def build_graph(ask=None, prompt_version="v2", use_summary=False):
    n = make_nodes(ask, prompt_version, use_summary)
    g = StateGraph(State)
    for name, fn in n.items():
        g.add_node(name, fn)
    g.add_edge(START, "parse")
    g.add_edge("parse", "validate")
    g.add_conditional_edges("validate", lambda s: "plan" if s["status"] == "valid" else "report", {"plan": "plan", "report": "report"})
    g.add_edge("plan", "calculate")
    g.add_edge("calculate", "verify")
    g.add_conditional_edges("verify", lambda s: ("calculate" if s.get("retry_pending") else "abstain") if s["verification"]["status"] == "failed" else "report",
                            {"calculate": "calculate", "abstain": "abstain", "report": "report"})
    g.add_edge("abstain", "report")
    g.add_edge("report", END)
    return g.compile()


def _init(text, case_input):
    return {"input_text": text, "case_input": case_input, "retries": 0, "timings": {}, "trace": []}


def stream_pipeline(text=None, ask=None, case_input=None, prompt_version="v2", use_summary=False):
    """Yield (node, update) as each node completes. The merged final state is the last yield: ("__final__", state)."""
    graph = build_graph(ask, prompt_version, use_summary)
    state = _init(text, case_input)
    for chunk in graph.stream(state, stream_mode="updates"):
        for node, upd in chunk.items():
            for k, v in upd.items():
                if k == "timings":
                    state["timings"] = _merge(state.get("timings"), v)
                elif k == "trace":
                    state["trace"] = state.get("trace", []) + v
                else:
                    state[k] = v
            yield node, upd
    yield "__final__", state


def run_pipeline(text=None, ask=None, case_input=None, prompt_version="v2", use_summary=False):
    final = None
    t0 = time.time()
    for node, payload in stream_pipeline(text, ask, case_input, prompt_version, use_summary):
        if node == "__final__":
            final = payload
    final["total_seconds"] = round(time.time() - t0, 3)
    return final


def apply_answers(case_json, answers, confirmed_defaults=()):
    """Merge the user's answers (flat field names -> numbers or a section label) into a case dict. Missing-field entries that now have a value are removed.
    A default the user confirmed (e.g. Kx = Ky = 1.0) is recorded in `assumptions`. Returns a new dict; the caller re-runs the pipeline with case_input."""
    from agent.design_case import _PATHS
    c = copy.deepcopy(case_json)
    for name, val in answers.items():
        if val is None or val == "":
            continue
        path = _PATHS[name]
        if len(path) == 1:
            c[path[0]] = val
        else:
            c.setdefault(path[0], {})[path[1]] = val
        if name in confirmed_defaults:
            c.setdefault("assumptions", []).append(f"{name} = {val:g} (default confirmed by the user)")
    answered = {n for n, v in answers.items() if v not in (None, "")}
    miss = [m for m in c.get("missing_fields", []) if m not in answered]
    g = c.get("geometry", {})
    for ax in ("x", "y"):    # a declared effective length is replaced by whichever of its parts (L, K) is still unknown
        if f"Lc{ax}_ft" in miss and {f"L{ax}_ft", f"K{ax}"} & answered:
            miss.remove(f"Lc{ax}_ft")
            if g.get(f"L{ax}_ft") is None and g.get("L_ft") is None:
                miss.append(f"L{ax}_ft")
            if g.get(f"K{ax}") is None:
                miss.append(f"K{ax}")
    c["missing_fields"] = sorted(set(miss))
    return c


def to_jsonable(state):
    """The saved form of a run: everything except live objects."""
    out = {k: v for k, v in state.items() if k not in ("case", "case_input")}
    out["case_input"] = state.get("case_input")
    return out
