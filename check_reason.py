"""板端单文件应用的离线自检：不连设备、不调网络，只验模型判断与审核层。

用法：python check_reason.py
"""
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("app", HERE / "main.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

FAILS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


def label_of(key):
    sample = app.SAMPLES[key]
    return app.parse_label({**sample["ocr"], "packaging": sample["packaging"]})


def fake_reason(level, texts, confidence=0.9, suggestion="", need_rescan=False):
    return {"level": level,
            "reasons": [{"text": t, "basis": "other", "members": []} for t in texts],
            "suggestion": suggestion, "confidence": confidence,
            "need_rescan": need_rescan, "missing_info": [], "latency_ms": 800}


# 1. 解析层：非法等级必须拒绝
app.chat_text = lambda model, prompt, timeout=30: json.dumps(
    {"level": "red", "reasons": ["含花生（小宝过敏）"], "confidence": 0.88,
     "suggestion": "换无坚果款"}, ensure_ascii=False)
reason = app.model_reason(label_of("mixed_nuts"), b"")
check("model_reason 解析正常", reason["level"] == "red" and reason["reasons"][0]["text"].startswith("含花生"))
check("model_reason 记录耗时", isinstance(reason["latency_ms"], int) and reason["latency_ms"] >= 0)

app.chat_text = lambda model, prompt, timeout=30: json.dumps({"level": "紫色", "reasons": []}, ensure_ascii=False)
try:
    app.model_reason(label_of("mixed_nuts"), b"")
    check("非法等级被拒绝", False, "没有抛异常")
except app.Notice:
    check("非法等级被拒绝", True)

# 2. 审核层：硬约束能否决模型
nuts = label_of("mixed_nuts")
rule_nuts = app.evaluate(nuts)
check("规则对坚果判红", rule_nuts["level"] == "red", rule_nuts["level"])
g = app.guard(nuts, rule_nuts, fake_reason("green", ["坚果本身营养不错"]))
codes = [h["code"] for h in g["guardrail"]["hits"]]
check("过敏硬约束否决模型", g["level"] == "red" and g["decision_source"] == "model_guarded" and "safety_override" in codes, codes)
check("否决后仍显示不建议买", g["headline"] == "不建议买")

# 3. 模型更严格
oats = label_of("oats_instant")
rule_oats = app.evaluate(oats)
check("规则对水果麦片判黄", rule_oats["level"] == "yellow", rule_oats["level"])
g2 = app.guard(oats, rule_oats, fake_reason("red", ["糖 18g/100g，占妈妈今日额度 72%"]))
check("模型更严格被保留", g2["level"] == "red" and g2["decision_source"] == "model", g2["level"])

# 4. 软阈值分歧：guarded 策略下按规则
g3 = app.guard(oats, rule_oats, fake_reason("green", ["配料简单，可以买"]))
check("模型放松被拦回", g3["level"] == "yellow" and "soft_downgrade_blocked" in [h["code"] for h in g3["guardrail"]["hits"]])

# 5. 数字核对：编造的数字不上屏
g4 = app.guard(oats, rule_oats, fake_reason("yellow", ["每份糖只有 7g，很健康", "含植脂末（妈妈 孕期避开）"]))
shown = " ".join(line["text"] for line in g4["lines"])
check("编造数字被丢弃", "7g" not in shown and "ungrounded_reason" in [h["code"] for h in g4["guardrail"]["hits"]], shown)
check("真实理由仍上屏", "植脂末" in shown, shown)

# 6. 界面数据结构：lines 是 {text, level} 且不超过 3 条
check("lines 结构与条数正确",
      all(set(x) == {"text", "level"} for x in g4["lines"]) and len(g4["lines"]) <= 3, g4["lines"])
check("播报里带建议", "换无坚果款" in app.guard(nuts, rule_nuts, fake_reason("red", ["可能含微量花生（小宝过敏）"], suggestion="换无坚果款"))["speech"])

# 7. 低置信模型不能洗白红色
g5 = app.guard(nuts, rule_nuts, fake_reason("green", ["看着没问题"], confidence=0.2))
check("低置信不能洗白红色", g5["level"] == "red" and "low_confidence" in [h["code"] for h in g5["guardrail"]["hits"]])

# 8. 端到端：模型挂了也能出结论（走 recognize_job）
ocr_text = "配料：燕麦片、白砂糖、植脂末。营养成分表 每100g 能量1820kJ 糖18g 钠210mg"
raw = dict(app.SAMPLES["oats_instant"]["ocr"])


def fake_chat(model, prompt, jpg, timeout=45):
    if model == app.OCR_MODEL:
        return ocr_text
    if "包装状态" in prompt:
        return json.dumps({"ok": True, "issues": [], "confidence": 0.9})
    return json.dumps(raw, ensure_ascii=False)


def boom(model, prompt, timeout=30):
    raise TimeoutError("boom")


app.chat = fake_chat
app.chat_text = boom
result = app.recognize_job(b"\xff\xd8fake\xff\xd9")
verdict = result["verdict"]
check("模型超时仍返回规则结论",
      verdict["level"] == "yellow" and verdict["decision_source"] == "rule"
      and "no_model" in [h["code"] for h in verdict["guardrail"]["hits"]], verdict.get("guardrail"))

# 9. 端到端：模型在线时由模型拍板
app.chat_text = lambda model, prompt, timeout=30: json.dumps(
    {"level": "red", "reasons": ["糖 18g/100g，占妈妈今日额度 72%"], "confidence": 0.85,
     "suggestion": "换全麦款"}, ensure_ascii=False)
result2 = app.recognize_job(b"\xff\xd8fake\xff\xd9")
check("模型在线时结论由模型给出",
      result2["verdict"]["level"] == "red" and result2["verdict"]["decision_source"] == "model",
      result2["verdict"]["decision_source"])

print()
print("失败 %d 项" % len(FAILS) if FAILS else "全部通过")
sys.exit(1 if FAILS else 0)
