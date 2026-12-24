"""松果货架顾问 | 板端单文件应用（松果 CAM / MaixCAM2 / MaixPy 4.12.6）

超市货架前拍一张包装照片：
- 拍照只定格，不自动上传；点「识别这件」才会把这一张 JPEG 发给 MAP（MiniCPM-OCR + MiniCPM-V）。
- 标签 + 家庭档案（内置）在本地算出 绿/黄/红 结论，屏幕显示结论、三行理由和营养条。
- 点「朗读」才把播报文字发给 VoxCPM2 合成语音（SSE 收齐 WAV 后用 aplay 播放）。
- 「示例」是离线样例：不上传任何内容，用于没配个人 Key / 没网时验收界面与规则。
- 一次启动完成一件；上一件结果存在 /tmp，下次打开可「对比上一件」。

个人 Key 由本人在电脑终端运行 `python tools/board.py set-key` 写入 /run/first_lens/key，
应用只读取，不在屏幕、日志或网络请求之外暴露。运行本程序即表示开始使用本应用的全部功能。
"""
import base64
import contextlib
import json
import os
import queue
import re
import signal
import ssl
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# ----------------------------------------------------------------------------- 配置
APP_ID = 'pinecam_shopper'
TITLE = '货架顾问'
ORIGIN = 'https://api.modelbest.cn'
OCR_MODEL = 'MiniCPM-OCR-1.0'
VLM_MODEL = 'MiniCPM-V-4.7-1B'
SPEECH_MODEL = 'VoxCPM2'
FONT = '/maixapp/share/font/SourceHanSansCN-Regular.otf'
KEY_PATHS = [Path('/run/first_lens/key'), Path('/run/pinecam_shopper/key')]
BUSY = Path('/maixapp/modelbest/run/busy')
LAST_FILE = Path('/tmp/pinecam_shopper_last.json')
DEBUG_IMAGES = os.environ.get('MAIXPY_DEBUG_IMAGES') == '1'
PROBE = os.environ.get('SHOPPER_PROBE') == '1'
LOW_CONFIDENCE = 0.45

W, H = 640, 480


class Notice(Exception):
    """只包含适合在屏幕显示的短句。"""


# ----------------------------------------------------------------------------- 家庭档案
PROFILE = {
    'family_name': '示例家庭',
    'members': [
        {'name': '小宝', 'role': '3 岁儿童', 'allergens': ['花生', '乳'], 'avoid': [], 'avoid_level': 'red', 'limits': {}},
        {'name': '妈妈', 'role': '孕期', 'allergens': [], 'avoid': ['酒精', '植脂末', '代可可脂'],
         'avoid_level': 'yellow', 'limits': {'sugar_g': 25, 'sodium_mg': 2000}},
        {'name': '爸爸', 'role': '控糖', 'allergens': [], 'avoid': [], 'avoid_level': 'yellow',
         'limits': {'sugar_g': 25}},
    ],
}

# ----------------------------------------------------------------------------- 离线样例（OCR 期望输出 + 包装状态）
SAMPLES = {
    'oats_instant': {
        'ocr': {'name': '香甜水果燕麦片', 'category': '麦片', 'net_content': '300g',
                'ingredients': '燕麦片、白砂糖、植脂末（葡萄糖浆、氢化植物油、乳化剂）、冻干草莓、食用香精',
                'allergen_statement': '含有：小麦（含麸质）',
                'nutrition': {'basis': '100g', 'energy_kj': 1820, 'protein_g': 7.6, 'fat_g': 13.5,
                              'carbs_g': 68.0, 'sugar_g': 18.0, 'sodium_mg': 210},
                'days_to_expiry': 120, 'confidence': 0.93},
        'packaging': {'ok': True, 'issues': []}},
    'oats_wholegrain': {
        'ocr': {'name': '原味全麦燕麦片', 'category': '麦片', 'net_content': '500g',
                'ingredients': '全麦燕麦片', 'allergen_statement': '含有：小麦（含麸质）',
                'nutrition': {'basis': '100g', 'energy_kj': 1580, 'protein_g': 13.2, 'fat_g': 6.8,
                              'carbs_g': 60.5, 'sugar_g': 1.2, 'sodium_mg': 5},
                'days_to_expiry': 200, 'confidence': 0.96},
        'packaging': {'ok': True, 'issues': []}},
    'yogurt_drink': {
        'ocr': {'name': '原味风味酸奶', 'category': '乳品', 'net_content': '200g',
                'ingredients': '生牛乳、白砂糖、乳清蛋白粉、乳酸菌、食品用香精',
                'allergen_statement': '含有：牛奶、乳制品',
                'nutrition': {'basis': 'per_serving', 'serving_size_g': 200, 'energy_kj': 380,
                              'protein_g': 6.4, 'fat_g': 6.0, 'carbs_g': 26.0, 'sugar_g': 25.0,
                              'sodium_mg': 110},
                'days_to_expiry': 5, 'confidence': 0.91},
        'packaging': {'ok': True, 'issues': []}},
    'mixed_nuts': {
        'ocr': {'name': '盐焗混合坚果', 'category': '坚果', 'net_content': '100g',
                'ingredients': '巴旦木、腰果、核桃、榛子、海盐',
                'allergen_statement': '含有：坚果（巴旦木、腰果、核桃、榛子）。本生产线也加工含花生的食品，可能含有微量花生。',
                'nutrition': {'basis': '100g', 'energy_kj': 2500, 'protein_g': 18.0, 'fat_g': 48.0,
                              'carbs_g': 20.0, 'sugar_g': 4.2, 'sodium_mg': 420},
                'days_to_expiry': 90, 'confidence': 0.94},
        'packaging': {'ok': True, 'issues': []}},
    'soda_cracker': {
        'ocr': {'name': '原味苏打饼干', 'category': '饼干', 'net_content': '200g',
                'ingredients': '小麦粉、植物油、碳酸氢钠、食用盐、酵母、麦芽糖浆',
                'allergen_statement': '含有：小麦（含麸质）',
                'nutrition': {'basis': '100g', 'energy_kj': 1900, 'protein_g': 8.5, 'fat_g': 14.0,
                              'carbs_g': 70.0, 'sugar_g': 3.1, 'sodium_mg': 760},
                'days_to_expiry': 150, 'confidence': 0.9},
        'packaging': {'ok': True, 'issues': []}},
    'candy_gummy': {
        'ocr': {'name': '水果软糖', 'category': '糖果', 'net_content': '50g',
                'ingredients': '白砂糖、葡萄糖浆、明胶、浓缩果汁、食用香精、食用色素',
                'allergen_statement': '',
                'nutrition': {'basis': '100g', 'energy_kj': 1450, 'protein_g': 4.2, 'fat_g': 0.1,
                              'carbs_g': 84.0, 'sugar_g': 62.0, 'sodium_mg': 30},
                'days_to_expiry': 200, 'confidence': 0.92},
        'packaging': {'ok': True, 'issues': []}},
    'puffed_rice': {
        'ocr': {'name': '芝士米饼', 'category': '膨化食品', 'net_content': '120g',
                'ingredients': '大米、植物油、芝士粉、食用盐',
                'allergen_statement': '含有：乳制品',
                'nutrition': {'basis': '100g', 'energy_kj': 2050, 'protein_g': 6.1, 'fat_g': 22.0,
                              'carbs_g': 66.0, 'sugar_g': 2.8, 'sodium_mg': 380},
                'days_to_expiry': 60, 'confidence': 0.88},
        'packaging': {'ok': False, 'issues': ['胀袋']}},
}

# MiniCPM-OCR-1.0 是文档解析模型：返回的是标签全文（Markdown），不保证按提示输出 JSON；
# 所以流程是 OCR 出全文 → MiniCPM-V 结合照片和全文抽取结构化字段 → 本地规则判定。
OCR_PROMPT = '请完整识别图片中的所有文字，按从上到下的顺序输出，数字和单位保持原样。'

EXTRACT_PROMPT = """下面是超市货架上预包装食品标签的 OCR 文本，并附有同一张包装照片。请输出标签的结构化信息，只输出一个 JSON 对象，不要输出解释或代码块。
字段：
{
  "name": "商品名称（品牌+品名）",
  "category": "品类，如 麦片/饼干/乳品/坚果/饮料",
  "net_content": "净含量，如 300g",
  "ingredients": "配料表原文，完整照抄配料",
  "allergen_statement": "致敏物质提示原文；没有就空字符串",
  "nutrition": {
    "basis": "100g 或 per_serving",
    "serving_size_g": 每份克数，仅 per_serving 时填数字,
    "energy_kj": 数字, "protein_g": 数字, "fat_g": 数字, "carbs_g": 数字,
    "sugar_g": 糖的数字（没标糖就不填此键）,
    "sodium_mg": 钠的数字（单位 mg）
  },
  "days_to_expiry": 距离保质期结束的天数（整数，看不清或没写就 null）,
  "confidence": 0~1，表示这次识别有多确定
}
规则：
- 能量用 kJ，钠用 mg，其余营养素用 g；单位不同时先换算。
- 营养成分表如果是“每份”，把 basis 填 per_serving 并给出 serving_size_g，不要自己换算。
- “可能含有微量花生”这类属于 allergen_statement，照抄原文。
- 看不清的字段直接省略或填 null，禁止猜测和编造。

OCR 文本：
---
{OCR_TEXT}
---"""

VLM_PROMPT = """你在超市货架前检查一盒预包装食品的包装状态。只输出 JSON：
{"ok": true/false, "issues": ["胀袋" / "破损" / "结霜" / "喷码模糊" ...], "confidence": 0~1}
没有明显问题就 ok=true、issues=[]。不确定时把问题写进 issues，不要臆造。"""

# ----------------------------------------------------------------------------- 解析与规则（纯 Python，可离线自测）
ALLERGEN_LEXICON = {
    '花生': ['花生', 'peanut'],
    '乳': ['乳制品', '牛奶', '乳粉', '奶粉', '乳清', '奶油', '黄油', '奶酪', '芝士', '炼乳', '酸奶', '干酪', 'milk', 'whey'],
    '小麦': ['小麦', '麸质', '面筋', 'gluten', 'wheat'],
    '大豆': ['大豆', '黄豆', '豆粉', 'soy'],
    '鸡蛋': ['鸡蛋', '蛋清', '蛋黄', '全蛋', '蛋白液'],
    '坚果': ['坚果', '杏仁', '腰果', '核桃', '榛子', '开心果', '碧根果', '夏威夷果', '巴旦木'],
    '鱼': ['鱼类', '鱼肉', '鱼粉', '鳕鱼', '三文鱼', '金枪鱼'],
    '甲壳类': ['虾', '蟹', '甲壳', '贝类', '蛤', '鱿鱼'],
    '芝麻': ['芝麻'],
    '亚硫酸盐': ['亚硫酸', '二氧化硫'],
}
TRACE_MARKERS = ['可能含有', '可能含', '微量', '共线', '同一生产线', '也加工', '同线', '交叉污染', '本生产线']
NUTRIENT_ALIASES = {
    'energy_kj': ['energy_kj', 'energy', '能量'],
    'protein_g': ['protein_g', 'protein', '蛋白质'],
    'fat_g': ['fat_g', 'fat', '脂肪'],
    'carbs_g': ['carbs_g', 'carbohydrate', 'carbohydrates', '碳水', '碳水化合物'],
    'sugar_g': ['sugar_g', 'sugar', '糖', '蔗糖', '添加糖', '总糖'],
    'sodium_mg': ['sodium_mg', 'sodium', '钠'],
}
_NUM_RE = re.compile(r'-?\d+(?:\.\d+)?')

SUGAR_LOW = 5.0
SUGAR_HIGH = 15.0
SODIUM_LOW = 120.0
SODIUM_HIGH = 600.0
NEAR_EXPIRY_DAYS = 2
BUDGET_WARN_PCT = 50.0
BUDGET_RED_PCT = 100.0
LEVEL_LABEL = {'red': '不建议买', 'yellow': '可以买，适量', 'green': '可以买'}
LEVEL_RANK = {'green': 0, 'info': 0, 'yellow': 1, 'red': 2}


def _f(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = _NUM_RE.search(str(v).replace(',', ''))
    return float(m.group()) if m else None


def _fmt(v):
    return str(int(v)) if float(v).is_integer() else ('%g' % v)


def detect_allergens(text):
    out = []
    low = (text or '').lower()
    for canon, syns in ALLERGEN_LEXICON.items():
        if any(s.lower() in low for s in syns):
            out.append(canon)
    return out


def extract_allergens(ingredients, statement):
    declared, trace = [], []
    dec_parts, trc_parts = [], []
    for clause in re.split(r'[。；;\n]', statement or ''):
        c = clause.strip()
        if not c:
            continue
        (trc_parts if any(k in c for k in TRACE_MARKERS) else dec_parts).append(c)
    for a in detect_allergens(ingredients) + detect_allergens('；'.join(dec_parts)):
        if a not in declared:
            declared.append(a)
    for a in detect_allergens('；'.join(trc_parts)):
        if a not in trace and a not in declared:
            trace.append(a)
    return declared, trace


def parse_label(raw):
    raw = raw or {}
    nut_raw = raw.get('nutrition') or {}
    basis = str(raw.get('basis') or nut_raw.get('basis') or '100g').lower()
    serving_g = _f(nut_raw.get('serving_size_g') or raw.get('serving_size_g'))
    nutrition = {}
    for canon, aliases in NUTRIENT_ALIASES.items():
        val = None
        for k in aliases:
            if k in nut_raw:
                val = _f(nut_raw[k])
                if val is not None:
                    break
        if val is None:
            continue
        if canon == 'sodium_mg':
            unit = str(nut_raw.get('sodium_unit') or '').lower()
            if unit == 'g':
                val *= 1000.0
        nutrition[canon] = round(val, 2)
    if basis.startswith('serv') or basis.startswith('per_serv') or basis.startswith('每份'):
        if serving_g and serving_g > 0:
            nutrition = {k: round(v * 100.0 / serving_g, 2) for k, v in nutrition.items()}
    ingredients = str(raw.get('ingredients') or '').strip()
    statement = str(raw.get('allergen_statement') or '').strip()
    declared, trace = extract_allergens(ingredients, statement)
    for item in raw.get('allergens_declared') or []:
        c = item if item in ALLERGEN_LEXICON else next((k for k, v in ALLERGEN_LEXICON.items() if item in v), None)
        if c and c not in declared:
            declared.append(c)
    for item in raw.get('allergens_trace') or []:
        c = item if item in ALLERGEN_LEXICON else next((k for k, v in ALLERGEN_LEXICON.items() if item in v), None)
        if c and c not in trace and c not in declared:
            trace.append(c)
    days = raw.get('days_to_expiry')
    days_i = int(days) if isinstance(days, (int, float)) else None
    pkg = raw.get('packaging') or {}
    return {
        'name': str(raw.get('name') or raw.get('product_name') or '未识别商品').strip(),
        'category': str(raw.get('category') or '').strip(),
        'net_content': str(raw.get('net_content') or '').strip(),
        'ingredients': ingredients,
        'allergens_declared': declared,
        'allergens_trace': trace,
        'nutrition': nutrition,
        'days_to_expiry': days_i,
        'packaging_ok': bool(pkg.get('ok', True)),
        'packaging_issues': [str(x) for x in (pkg.get('issues') or [])],
        'confidence': float(raw.get('confidence') or 0.0),
    }


def _member_label(m):
    return (m['name'] + ' ' + m.get('role', '')).strip()


def evaluate(label):
    findings = []
    if not label['packaging_ok']:
        issue = '、'.join(label['packaging_issues']) or '包装异常'
        findings.append({'level': 'red', 'code': 'packaging', 'text': '包装异常：%s，不建议购买' % issue})
    for m in PROFILE['members']:
        hit_declared = [a for a in m['allergens'] if a in label['allergens_declared']]
        hit_trace = [a for a in m['allergens'] if a in label['allergens_trace'] and a not in hit_declared]
        for a in hit_declared:
            findings.append({'level': 'red', 'code': 'allergen', 'text': '含%s（%s过敏）' % (a, _member_label(m))})
        for a in hit_trace:
            findings.append({'level': 'red', 'code': 'allergen_trace',
                             'text': '可能含微量%s（%s过敏，建议避开）' % (a, _member_label(m))})
    text = label['ingredients'] or ''
    for m in PROFILE['members']:
        hits = [t for t in m['avoid'] if t in text]
        if hits:
            lv = m['avoid_level'] if m['avoid_level'] in ('red', 'yellow') else 'yellow'
            findings.append({'level': lv, 'code': 'avoid', 'text': '含%s（%s避开）' % ('、'.join(hits), _member_label(m))})
    n = label['nutrition']
    sugar = n.get('sugar_g')
    if sugar is None:
        findings.append({'level': 'info', 'code': 'sugar_missing', 'text': '标签未标示糖含量'})
    else:
        limits = [(m['name'], m['limits']['sugar_g']) for m in PROFILE['members'] if 'sugar_g' in m['limits']]
        if limits:
            name, limit = max(limits, key=lambda x: sugar / x[1])
            pct = round(sugar / limit * 100)
            if pct >= BUDGET_RED_PCT:
                findings.append({'level': 'red', 'code': 'sugar_budget',
                                 'text': '糖 %sg/100g，一份已超%s今日糖额度' % (_fmt(sugar), name)})
            elif pct >= BUDGET_WARN_PCT:
                findings.append({'level': 'yellow', 'code': 'sugar_budget',
                                 'text': '糖 %sg/100g，占%s今日额度 %d%%' % (_fmt(sugar), name, pct)})
            elif sugar <= SUGAR_LOW:
                findings.append({'level': 'green', 'code': 'sugar_low', 'text': '低糖（%sg/100g）' % _fmt(sugar)})
        else:
            if sugar > SUGAR_HIGH:
                findings.append({'level': 'yellow', 'code': 'sugar_high', 'text': '糖 %sg/100g，偏高' % _fmt(sugar)})
            elif sugar <= SUGAR_LOW:
                findings.append({'level': 'green', 'code': 'sugar_low', 'text': '低糖（%sg/100g）' % _fmt(sugar)})
    sodium = n.get('sodium_mg')
    if sodium is not None:
        if sodium > SODIUM_HIGH:
            findings.append({'level': 'yellow', 'code': 'sodium_high', 'text': '钠 %smg/100g，偏高' % _fmt(sodium)})
        elif sodium <= SODIUM_LOW:
            findings.append({'level': 'green', 'code': 'sodium_low', 'text': '低钠（%smg/100g）' % _fmt(sodium)})
    days = label['days_to_expiry']
    if days is not None:
        if days < 0:
            findings.append({'level': 'red', 'code': 'expired', 'text': '已过保质期'})
        elif days <= NEAR_EXPIRY_DAYS:
            findings.append({'level': 'yellow', 'code': 'near_expiry', 'text': '还剩 %d 天到期，临期需尽快吃' % days})
    if not any(f['level'] in ('red', 'yellow', 'green') for f in findings):
        findings.append({'level': 'green', 'code': 'clean', 'text': '配料与营养未见需提醒项'})

    priority = {'allergen': 0, 'allergen_trace': 1, 'packaging': 2, 'expired': 3}
    findings.sort(key=lambda f: (-LEVEL_RANK[f['level']], priority.get(f['code'], 9)))
    worst = 'green'
    for f in findings:
        if LEVEL_RANK[f['level']] > LEVEL_RANK[worst]:
            worst = f['level']
    negatives = [f for f in findings if f['level'] in ('red', 'yellow')]
    positives = [f for f in findings if f['level'] == 'green']
    lines = [{'text': f['text'], 'level': f['level']} for f in negatives][:3]
    if len(lines) < 3 and positives:
        lines.append({'text': positives[0]['text'], 'level': 'green'})
    headline = LEVEL_LABEL[worst]
    key = (negatives or positives or findings)[0]
    if worst == 'green':
        speech = '%s，可以买。%s。' % (label['name'], key['text'])
    else:
        speech = '%s，%s。%s。' % (label['name'], headline, key['text'])
    return {'level': worst, 'headline': headline, 'lines': lines, 'speech': speech, 'findings': findings}


def compare_labels(la, va, lb, vb):
    def sug(l):
        return l['nutrition'].get('sugar_g')

    def sod(l):
        return l['nutrition'].get('sodium_mg')
    sa, sb = sug(la), sug(lb)
    na, nb = sod(la), sod(lb)
    if LEVEL_RANK[va['level']] != LEVEL_RANK[vb['level']]:
        winner = 'a' if LEVEL_RANK[va['level']] < LEVEL_RANK[vb['level']] else 'b'
        w, l = (sa, sb) if winner == 'a' else (sb, sa)
        wn, ln = (na, nb) if winner == 'a' else (nb, na)
        if w is not None and l is not None and w < l:
            reason = '糖少 %d%%' % round((l - w) / max(l, 1e-9) * 100)
        elif wn is not None and ln is not None and wn < ln:
            reason = '钠更低'
        else:
            reason = '更符合你家情况'
    elif sa is not None and sb is not None and sa != sb:
        winner = 'a' if sa < sb else 'b'
        reason = '糖少 %d%%' % round(abs(sa - sb) / max(sa, sb) * 100)
    elif na is not None and nb is not None and na != nb:
        winner = 'a' if na < nb else 'b'
        reason = '钠更低'
    else:
        winner, reason = 'tie', '两款差不多'

    def bar(v, ref):
        if v is None:
            return 0.0
        return max(0.04, min(1.0, v / ref))

    rows = []
    if sa is not None or sb is not None:
        rows.append({'label': '糖 g/100g', 'a_text': _fmt(sa) if sa is not None else '未标',
                     'b_text': _fmt(sb) if sb is not None else '未标',
                     'a_bar': bar(sa, 30.0), 'b_bar': bar(sb, 30.0),
                     'better': 'a' if (sa is not None and (sb is None or sa < sb)) else ('b' if sb is not None and (sa is None or sb < sa) else '')})
    if na is not None or nb is not None:
        rows.append({'label': '钠 mg/100g', 'a_text': _fmt(na) if na is not None else '未标',
                     'b_text': _fmt(nb) if nb is not None else '未标',
                     'a_bar': bar(na, 800.0), 'b_bar': bar(nb, 800.0),
                     'better': 'a' if (na is not None and (nb is None or na < nb)) else ('b' if nb is not None and (na is None or nb < na) else '')})
    if winner == 'tie':
        speech = '两款差不多。%s%s，%s%s。' % (la['name'], va['headline'], lb['name'], vb['headline'])
    else:
        wl, wv = (la, va) if winner == 'a' else (lb, vb)
        speech = '选%s，%s，%s。' % (wl['name'], reason, wv['headline'])
    return {'winner': winner, 'reason': reason, 'rows': rows, 'speech': speech}


# ----------------------------------------------------------------------------- 模型判断 + 规则审核
# 分工：MiniCPM-OCR 看清文字 → MiniCPM-V 结合家庭档案判断 → 规则只做审核。
# 规则仍然出结论，但模型可以更严格，也可以解释为什么；规则负责否决模型的宽松结论。
REASON_PROMPT = """你是这个家庭的选购顾问。下面是家庭档案和已经识别出的食品标签，
请判断这件商品对这个家能不能买。

家庭档案（成员、过敏原、忌口、每日额度）：
{PROFILE}

食品标签（字段缺失代表没识别到，不要补全，也不要自己换算）：
{LABEL}

判断顺序：
1. 硬约束：家人过敏原（含“可能含有微量”）、家人忌口成分、包装异常（胀袋/破损）、已过期，任一命中就是 red。
2. 糖和钠：先算“这一份占谁今日额度的百分之多少”，再参考每 100g 高糖（>15g）高钠（>600mg）。
3. 都不触发是 green，只能少量吃是 yellow。
4. 理由只能用标签或档案里出现过的数字，禁止编造；标签没标糖就写“未标示糖含量”。
5. 最多 3 条理由，每条不超过 24 字，尽量点名是谁的限制。

只输出一个 JSON 对象，不要解释、不要代码块：
{"level": "red|yellow|green",
 "headline": "不建议买|可以买，适量|可以买",
 "reasons": [{"text": "含植脂末（妈妈 孕期避开）", "basis": "avoid", "members": ["妈妈"]}],
 "suggestion": "给购买者的一句建议，不超过 20 字",
 "confidence": 0.0,
 "need_rescan": false,
 "missing_info": []}
basis 只能取 allergen / allergen_trace / avoid / sugar / sodium / packaging / expiry / other。"""

HARD_CODES = ('allergen', 'allergen_trace', 'packaging', 'expired', 'sugar_budget')
HARD_BASIS = ('allergen', 'allergen_trace', 'packaging', 'expiry')
MODEL_MIN_CONF = 0.5
REASON_ENABLED = os.environ.get('SHOPPER_REASON', '1') != '0'
REASON_IMAGE = os.environ.get('SHOPPER_REASON_IMAGE') == '1'
REASON_LOG = os.environ.get('SHOPPER_REASON_LOG', '')


def chat_text(model, prompt, timeout=30):
    req = {'model': model, 'messages': [{'role': 'user', 'content': prompt}], 'stream': False}
    with post('/v1/chat/completions', req, timeout) as response:
        data = json.loads(response.read(2 * 1024 * 1024))
    answer = data['choices'][0]['message']['content']
    if not isinstance(answer, str) or not answer.strip():
        raise Notice('未收到文字，请重试')
    return answer


def model_reason(label, jpg):
    """让 MiniCPM-V 结合家庭档案做判断；失败一律抛异常，由调用方退回规则。"""
    prompt = (REASON_PROMPT.replace('{PROFILE}', json.dumps(PROFILE, ensure_ascii=False))
              .replace('{LABEL}', json.dumps(label, ensure_ascii=False)))
    started = time.monotonic()
    text = chat(VLM_MODEL, prompt, jpg, 30) if REASON_IMAGE else chat_text(VLM_MODEL, prompt, 30)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise Notice('判断结果格式异常')
    level = str(data.get('level', '')).strip().lower()
    if level not in ('red', 'yellow', 'green'):
        raise Notice('判断结论异常')
    reasons = []
    for item in data.get('reasons') or []:
        if isinstance(item, str):
            if item.strip():
                reasons.append({'text': item.strip()[:60], 'basis': 'other', 'members': []})
            continue
        if not isinstance(item, dict):
            continue
        body = str(item.get('text') or '').strip()
        if not body:
            continue
        basis = str(item.get('basis') or 'other').strip().lower()
        reasons.append({'text': body[:60],
                        'basis': basis if basis in ('allergen', 'allergen_trace', 'avoid', 'sugar',
                                                    'sodium', 'packaging', 'expiry', 'other') else 'other',
                        'members': [str(m) for m in (item.get('members') or [])]})
    try:
        confidence = float(data.get('confidence', 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    return {'level': level,
            'reasons': reasons[:3],
            'suggestion': str(data.get('suggestion') or '').strip()[:40],
            'confidence': max(0.0, min(1.0, confidence)),
            'need_rescan': bool(data.get('need_rescan', False)),
            'missing_info': [str(x) for x in (data.get('missing_info') or [])],
            'latency_ms': int((time.monotonic() - started) * 1000)}


def fact_numbers(label):
    """给模型看过的事实里出现过的数字，用来核对模型有没有编数字。"""
    blob = json.dumps(label, ensure_ascii=False) + json.dumps(PROFILE, ensure_ascii=False)
    nums = set()
    for m in _NUM_RE.findall(blob):
        nums.add(m)
        if '.' in m:
            trimmed = m.rstrip('0').rstrip('.')
            if trimmed:
                nums.add(trimmed)
    sugar = label['nutrition'].get('sugar_g')
    if sugar is not None:
        for m in PROFILE['members']:
            limit = m['limits'].get('sugar_g')
            if limit:
                nums.add(str(int(round(sugar / limit * 100))))
    nums.update(('100', '1000'))
    return nums


def _merge_lines(reason_lines, rule):
    out, seen = [], {}
    candidates = [(r['text'], None) for r in reason_lines]
    candidates += [(f['text'], f['level']) for f in rule['findings'] if f['level'] in ('red', 'yellow')]
    for text, level in candidates:
        text = (text or '').strip()
        if not text:
            continue
        core = text.split('（')[0].strip()
        if core in seen:
            index = seen[core]
            if len(text) > len(out[index]['text']):
                out[index] = {'text': text, 'level': out[index]['level']}
            continue
        seen[core] = len(out)
        out.append({'text': text, 'level': level or rule['level']})
        if len(out) >= 3:
            break
    if not out:
        out = list(rule['lines'][:3])
    return out


def guard(label, rule, reason):
    """审核层：硬约束否决、数字核对、低置信兜底。返回最终 verdict。"""
    allowed = fact_numbers(label)
    hits, kept = [], []
    for item in reason['reasons']:
        bad = [n for n in _NUM_RE.findall(item['text']) if n not in allowed]
        if bad:
            hits.append({'code': 'ungrounded_reason',
                         'detail': '理由里有标签没有的数字 %s，已丢弃：%s' % (bad, item['text'])})
            continue
        kept.append(item)

    rule_level, model_level = rule['level'], reason['level']
    final, source = model_level, 'model'
    if reason['confidence'] < MODEL_MIN_CONF and rule_level == 'red':
        final, source = rule_level, 'rule'
        hits.append({'code': 'low_confidence',
                     'detail': '模型置信度 %.2f 偏低且规则判红，采用规则结论' % reason['confidence']})
    elif LEVEL_RANK[model_level] < LEVEL_RANK[rule_level]:
        hard = [f for f in rule['findings'] if f['code'] in HARD_CODES and f['level'] == 'red']
        if hard:
            final, source = 'red', 'model_guarded'
            hits.append({'code': 'safety_override',
                         'detail': '模型结论比硬约束宽松，已否决：' + '；'.join(f['text'] for f in hard)})
        else:
            final, source = rule_level, 'model_guarded'
            hits.append({'code': 'soft_downgrade_blocked',
                         'detail': '模型 %s 比规则 %s 宽松，按规则执行' % (model_level, rule_level)})
    elif LEVEL_RANK[model_level] > LEVEL_RANK[rule_level]:
        hits.append({'code': 'model_stricter',
                     'detail': '模型 %s 比规则 %s 更严格，保留模型结论' % (model_level, rule_level)})
    else:
        hits.append({'code': 'agree', 'detail': '模型与规则一致：%s' % final})

    lines = _merge_lines(kept, rule)
    for line in lines:
        if line['level'] not in ('red', 'yellow', 'green'):
            line['level'] = final
    findings = list(rule['findings']) + [
        {'level': final, 'code': 'model', 'text': r['text'], 'members': r['members']} for r in kept]

    top = lines[0]['text']
    headline = LEVEL_LABEL[final]
    if final == 'green':
        speech = '%s，可以买。%s。' % (label['name'], top)
    else:
        speech = '%s，%s。%s。' % (label['name'], headline, top)
    suggestion = reason['suggestion'].rstrip('。')
    if suggestion and final != 'green' and len(speech) < 55:
        speech += suggestion + '。'

    return {'level': final, 'headline': headline, 'lines': lines, 'speech': speech,
            'findings': findings, 'decision_source': source,
            'guardrail': {'source': source, 'rule_level': rule_level, 'model_level': model_level,
                          'model_confidence': reason['confidence'],
                          'model_latency_ms': reason['latency_ms'], 'hits': hits}}


def log_reason(label, verdict):
    if not REASON_LOG:
        return
    record = {'product': label['name'], 'level': verdict['level'],
              'decision_source': verdict.get('decision_source'),
              'rule_level': (verdict.get('guardrail') or {}).get('rule_level'),
              'model_level': (verdict.get('guardrail') or {}).get('model_level'),
              'model_latency_ms': (verdict.get('guardrail') or {}).get('model_latency_ms'),
              'hits': [h['code'] for h in (verdict.get('guardrail') or {}).get('hits', [])]}
    try:
        with open(REASON_LOG, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


def build_offline(key):
    d = SAMPLES[key]
    raw = dict(d['ocr'])
    raw['packaging'] = d['packaging']
    label = parse_label(raw)
    return {'label': label, 'verdict': evaluate(label), 'key': key}


def demo_screens():
    a = build_offline('oats_instant')
    b = build_offline('oats_wholegrain')
    screens = [
        {'type': 'scan', 'label': a['label'], 'verdict': a['verdict']},
        {'type': 'compare', 'a': a['label'], 'va': a['verdict'], 'b': b['label'], 'vb': b['verdict'],
         'comp': compare_labels(a['label'], a['verdict'], b['label'], b['verdict'])},
    ]
    for k in ('mixed_nuts', 'yogurt_drink', 'soda_cracker', 'candy_gummy', 'puffed_rice'):
        r = build_offline(k)
        screens.append({'type': 'scan', 'label': r['label'], 'verdict': r['verdict']})
    return screens


# ----------------------------------------------------------------------------- MAP 模型接口
def key():
    for path in KEY_PATHS:
        try:
            if path.is_symlink() or path.stat().st_mode & 0o077:
                raise Notice('密钥文件权限有误，请重新配置')
            value = path.read_text().strip()
        except FileNotFoundError:
            continue
        except OSError:
            continue
        if not value or not value.isascii() or not all(33 <= ord(c) <= 126 for c in value):
            raise Notice('个人 Key 格式有误')
        return value
    raise Notice('未配置个人 Key：电脑终端运行 tools/board.py set-key')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_KEY_STATE = []


def key_available():
    """用于按钮着色的缓存判断；真正的校验仍在发送前调用 key()。"""
    if not _KEY_STATE:
        try:
            key()
            _KEY_STATE.append(True)
        except Notice:
            _KEY_STATE.append(False)
    return _KEY_STATE[0]


def post(endpoint, payload, timeout=45):
    body = json.dumps(payload, ensure_ascii=False).encode()
    headers = {'Authorization': 'Bearer ' + key(), 'Content-Type': 'application/json'}
    req = urllib.request.Request(ORIGIN + endpoint, data=body, headers=headers, method='POST')
    ctx = ssl.create_default_context()
    client = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ctx))
    return client.open(req, timeout=timeout)


def _jpeg_ok(jpg):
    return jpg[:2] == b'\xff\xd8' and jpg[-2:] == b'\xff\xd9' and len(jpg) <= 4 * 1024 * 1024


def chat(model, prompt, jpg, timeout=45):
    if not _jpeg_ok(jpg):
        raise Notice('照片格式有误，请重拍')
    content = [{'type': 'text', 'text': prompt},
               {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(jpg).decode()}}]
    req = {'model': model, 'messages': [{'role': 'user', 'content': content}], 'stream': False}
    with post('/v1/chat/completions', req, timeout) as response:
        data = json.loads(response.read(2 * 1024 * 1024))
    answer = data['choices'][0]['message']['content']
    if not isinstance(answer, str) or not answer.strip():
        raise Notice('未收到文字，请重试')
    return answer


def extract_json(text):
    t = text.strip()
    if t.startswith('```'):
        t = t.strip('`').strip()
        if t.lower().startswith('json'):
            t = t[4:]
        t = t.strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    start, end = t.find('{'), t.rfind('}')
    if start >= 0 and end > start:
        try:
            return json.loads(t[start:end + 1])
        except Exception:
            pass
    raise Notice('模型输出解析失败，请重拍')


def recognize_job(jpg):
    ocr_text = chat(OCR_MODEL, OCR_PROMPT, jpg).strip()
    if len(ocr_text) < 4:
        raise Notice('没看清标签，请靠近重拍')
    prompt = EXTRACT_PROMPT.replace('{OCR_TEXT}', ocr_text[:6000])
    raw = extract_json(chat(VLM_MODEL, prompt, jpg))
    if not isinstance(raw, dict) or not raw:
        raise Notice('没看清标签，请靠近重拍')
    try:
        pkg = extract_json(chat(VLM_MODEL, VLM_PROMPT, jpg))
        if isinstance(pkg, dict):
            raw['packaging'] = pkg
    except Notice:
        raise
    except Exception:
        raw.setdefault('packaging', {'ok': True, 'issues': []})  # 包装检查失败不覆盖主结论
    label = parse_label(raw)
    if label['confidence'] and label['confidence'] < LOW_CONFIDENCE:
        raise Notice('没看清，请靠近一点重拍')
    verdict = evaluate(label)
    reason = None
    if REASON_ENABLED:
        try:
            reason = model_reason(label, jpg)
        except Exception as exc:  # 模型不可用、超时、输出非法：退回规则结论，不阻断扫描
            verdict['guardrail'] = {'source': 'rule',
                                    'hits': [{'code': 'no_model',
                                              'detail': '模型判断不可用：%s' % friendly(exc)}]}
    if reason is not None:
        if reason['need_rescan']:
            raise Notice('没看清，请靠近一点重拍')
        verdict = guard(label, verdict, reason)
    if 'decision_source' not in verdict:
        verdict['decision_source'] = 'rule'
    log_reason(label, verdict)
    return {'label': label, 'verdict': verdict}


def speech_pcm(text):
    args = {'model': SPEECH_MODEL, 'input': '(亲切)' + text, 'response_format': 'wav'}
    wav = bytearray()
    done = False
    started = time.monotonic()
    with post('/v1/audio/speech', args, 45) as response:
        for line in response:
            if time.monotonic() - started > 65:
                raise Notice('朗读超时，文字仍可查看')
            if not line.startswith(b'data:'):
                continue
            event = json.loads(line[5:].strip())
            kind = event.get('type')
            if kind == 'speech.audio.done':
                done = True
                break
            if kind == 'speech.audio.delta':
                wav.extend(base64.b64decode(event.get('audio') or event['delta'], validate=True))
                if len(wav) > 8 * 1024 * 1024:
                    raise Notice('音频过长，请缩短回答')
            if kind == 'error':
                raise Notice('语音合成失败，请核实语音权限')
    if not done or len(wav) < 44 or wav[:4] != b'RIFF' or wav[8:12] != b'WAVE':
        raise Notice('音频未收全，文字仍可查看')
    return parse_wav(bytes(wav))


def parse_wav(wav):
    """流式 WAV 的 RIFF/data 长度是占位 0xFFFFFFFF：按块头找 fmt 与 data，从 data 取到结尾。
    返回 (16bit 单声道 PCM, 采样率)。"""
    pos = 12
    rate = channels = bits = fmt_tag = 0
    data = None
    while pos + 8 <= len(wav):
        cid = wav[pos:pos + 4]
        size = struct.unpack('<I', wav[pos + 4:pos + 8])[0]
        if cid == b'fmt ' and pos + 24 <= len(wav):
            fmt_tag, channels, rate, _, _, bits = struct.unpack('<HHIIHH', wav[pos + 8:pos + 24])
        elif cid == b'data':
            data = wav[pos + 8:]
            break
        pos += 8 + size + (size & 1)
        if fmt_tag and pos > len(wav):
            break
    if data is None or fmt_tag != 1 or bits != 16 or not (8000 <= rate <= 96000) or channels not in (1, 2):
        raise Notice('音频格式与示例不符')
    if channels == 2:
        frames = len(data) // 4
        mono = bytearray(frames * 2)
        for i in range(frames):
            left = struct.unpack_from('<h', data, i * 4)[0]
            right = struct.unpack_from('<h', data, i * 4 + 2)[0]
            struct.pack_into('<h', mono, i * 2, (left + right) // 2)
        data = bytes(mono)
    pcm = data[:rate * 2 * 35]
    if len(pcm) < 2:
        raise Notice('音频为空')
    return pcm, rate


def friendly(error):
    if isinstance(error, Notice):
        return str(error)
    if isinstance(error, urllib.error.HTTPError):
        if error.code in (401, 403):
            return '请检查个人 Key 和模型权限'
        if error.code == 429:
            return '请检查额度，稍后再试'
        if error.code in (301, 302, 303, 307, 308):
            return '请求被重定向，请换免认证网络'
        return '服务返回 HTTP ' + str(error.code)
    if isinstance(error, (urllib.error.URLError, TimeoutError, ssl.SSLError, ConnectionError)):
        return '网络异常，请检查热点与设备时间'
    if isinstance(error, (FileNotFoundError, subprocess.SubprocessError)):
        return '无法播放，请检查音量和音频设备'
    return '响应异常，请核对模型与网络'


@contextlib.contextmanager
def in_use():
    pid = str(os.getpid())
    claimed = False
    if BUSY.parent.parent.is_dir():
        BUSY.parent.mkdir(exist_ok=True)
        try:
            with BUSY.open('x') as file:
                file.write(pid)
            claimed = True
        except FileExistsError:
            raise Notice('设备忙，请退出其他应用再开')
    try:
        yield
    finally:
        if claimed:
            try:
                if BUSY.read_text().strip() == pid:
                    BUSY.unlink()
            except OSError:
                pass


_LAST_SAVE = {}


def save_debug_image(img, name='current.jpg'):
    if not DEBUG_IMAGES:
        return
    now = time.monotonic()
    if now - _LAST_SAVE.get(name, 0.0) < 1.0:
        return
    _LAST_SAVE[name] = now
    run_dir = os.environ.get('MAIXPY_SKILL_RUN_DIR', '/tmp/maixpy_skill/manual')
    art = os.path.join(run_dir, 'artifacts')
    os.makedirs(art, exist_ok=True)
    path = os.path.join(art, name)
    img.save(path)
    print('MAIXPY_SKILL_IMAGE ' + path)


# ----------------------------------------------------------------------------- 界面渲染（MaixPy image 绘制）
def load_fonts(image):
    image.load_font('f48', FONT, size=46)
    image.load_font('f26', FONT, size=26)
    image.load_font('f18', FONT, size=18)


class Renderer:
    def __init__(self, image):
        self.image = image
        C = image.Color.from_rgb
        self.c = {
            'bg': C(11, 13, 16), 'panel': C(23, 27, 33), 'line': C(31, 41, 55),
            'text': C(243, 244, 246), 'muted': C(156, 163, 175), 'faint': C(107, 114, 128),
            'red': C(239, 68, 68), 'yellow': C(245, 158, 11), 'green': C(34, 197, 94),
            'white': C(255, 255, 255), 'ink': C(11, 13, 16),
            'blue': C(59, 130, 246), 'purple': C(168, 85, 247), 'dim': C(51, 65, 85),
            'chip': C(31, 41, 55), 'chip_text': C(203, 213, 225), 'track': C(20, 24, 33),
            'exit': C(60, 81, 91), 'safe': C(231, 67, 40),
        }
        self.level_color = {'red': self.c['red'], 'yellow': self.c['yellow'], 'green': self.c['green']}

    def font(self, name):
        self.image.set_default_font(name)

    def width(self, s):
        return self.image.string_size(s).width()

    def rect(self, canvas, x, y, w, h, color):
        canvas.draw_rect(int(x), int(y), int(w), int(h), color, thickness=-1)

    def text(self, canvas, x, y, s, color):
        canvas.draw_string(int(x), int(y), s, color)

    def center(self, canvas, y, s, color):
        self.text(canvas, max(0, (W - self.width(s)) // 2), y, s, color)

    def fit(self, s, max_w):
        if self.width(s) <= max_w:
            return s
        while len(s) > 1 and self.width(s + '…') > max_w:
            s = s[:-1]
        return s + '…'

    def wrap(self, s, max_w):
        lines, cur = [], ''
        for ch in s:
            if self.width(cur + ch) <= max_w:
                cur += ch
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
        return lines

    def button(self, canvas, x, y, w, h, label, bg, fg, font='f26'):
        self.rect(canvas, x, y, w, h, bg)
        self.font(font)
        tw = self.width(label)
        self.text(canvas, x + max(0, (w - tw) // 2), y + (h - 26) // 2, label, fg)


# ----------------------------------------------------------------------------- 应用状态机
class Shopper:
    def __init__(self):
        self.view = 'preview'      # preview / frozen / result / compare / demo
        self.busy = None           # None / asking / speaking
        self.note = '取景不会上传照片'
        self.ready = False
        self.stop = False
        self.pressed = False
        self.cam = None
        self.photo = None
        self.review = None
        self.jpg = b''
        self.result = None         # {'label','verdict'}
        self.last = None           # 上一件 result（持久化到 /tmp）
        self.prev = None           # 本次识别前的上一件，用于对比
        self.comp = None           # compare 视图数据
        self.demo = None
        self.demo_index = 0
        self.results = queue.Queue()
        self.player = None
        self.play_started = 0
        self.play_view = None
        self.R = None
        try:
            if LAST_FILE.is_file():
                self.last = json.loads(LAST_FILE.read_text())
        except Exception:
            self.last = None

    # ---- 摄像头 / 播放
    def close_camera(self):
        if self.cam is not None:
            with contextlib.suppress(Exception):
                self.cam.close()
            self.cam = None

    def begin(self, action, job, value):
        self.busy = action
        self.note = '识别中，请稍等' if action == 'asking' else '正在合成语音'

        def work():
            try:
                self.results.put((action, job(value), ''))
            except Exception as exc:
                self.results.put((action, None, friendly(exc)))
        threading.Thread(target=work, daemon=True).start()

    def advance(self):
        if self.player is not None:
            code = self.player.poll()
            if code is None and time.monotonic() - self.play_started < 40:
                return
            if code is None:
                self.player.kill()
                self.player.wait()
            self.player = None
            self.busy = None
            self.note = '播放完成' if code == 0 else '播放失败，请检查音频输出'
        try:
            kind, value, failure = self.results.get_nowait()
        except queue.Empty:
            return
        if kind == 'asking':
            self.busy = None
            if failure:
                self.note = failure
                return
            self.prev = self.last
            self.last = value
            self.result = value
            self.view = 'result'
            self.note = '识别完成 · ' + ('模型判断' if (value.get('verdict') or {}).get('decision_source') in ('model', 'model_guarded') else '规则兜底')
            try:
                LAST_FILE.write_text(json.dumps(value, ensure_ascii=False))
            except OSError:
                pass
        elif kind == 'speaking':
            if failure:
                self.busy = None
                self.note = failure
                return
            try:
                pcm, rate = value
                fd = os.memfd_create('shopper_audio')
                with os.fdopen(fd, 'w+b') as buffer:
                    buffer.write(pcm)
                    buffer.seek(0)
                    self.player = subprocess.Popen(
                        ['aplay', '-q', '-D', 'plughw:0,1', '-t', 'raw', '-f', 'S16_LE', '-r', str(rate), '-c', '1'],
                        stdin=buffer, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.note = '正在朗读'
                self.play_started = time.monotonic()
            except (OSError, AttributeError, TypeError, ValueError):
                self.busy = None
                self.note = '请检查 aplay 与扬声器'

    # ---- 触摸
    def touch(self, x, y, down, frame=None):
        tap = down and not self.pressed
        self.pressed = bool(down)
        if not tap:
            return
        if x >= 510 and y < 64:
            self.stop = True
            return
        if self.busy == 'asking':
            return
        if self.view == 'preview':
            if 410 <= y < 470:
                if 18 <= x < 402 and frame is not None and self.ready:
                    try:
                        photo = frame.copy()
                        self.review = photo.resize(352, 264)
                    except Exception:
                        self.note = '预览失败，请检查 MaixPy 版本'
                        return
                    self.photo = photo
                    self.jpg = b''
                    self.view = 'frozen'
                    self.note = '检查整张照片 · 点「识别这件」才会发送'
                elif 414 <= x < 622:
                    self.demo = self.demo or demo_screens()
                    self.demo_index = 0
                    self.view = 'demo'
                    self.note = ''
        elif self.view == 'frozen':
            if 396 <= y < 458:
                if self.cam is not None and 18 <= x < 168:
                    self.photo = self.review = None
                    self.jpg = b''
                    self.view = 'preview'
                    self.note = '取景不会上传照片'
                elif (self.cam is not None and 178 <= x < 622) or (self.cam is None and 18 <= x < 622):
                    if self.busy is not None:
                        return
                    try:
                        key()
                        if not self.jpg:
                            self.jpg = bytes(self.photo.to_jpeg(88).to_bytes())
                    except Notice as exc:
                        self.note = str(exc)
                        return
                    except Exception:
                        self.note = '照片生成失败，请重拍'
                        return
                    self.close_camera()
                    self.begin('asking', recognize_job, self.jpg)
        elif self.view == 'result':
            if self.busy == 'speaking':
                return
            if 412 <= y < 470:
                if 18 <= x < 168:
                    try:
                        key()
                    except Notice as exc:
                        self.note = str(exc)
                        return
                    self.begin('speaking', speech_pcm, self.result['verdict']['speech'])
                elif 178 <= x < 418 and self.prev is not None:
                    try:
                        a, b = self.prev, self.result
                        self.comp = compare_labels(a['label'], a['verdict'], b['label'], b['verdict'])
                        self.view = 'compare'
                        self.note = ''
                    except Exception:
                        self.note = '对比数据异常'
                elif 428 <= x < 622:
                    self.stop = True
        elif self.view == 'compare':
            if self.busy == 'speaking' or self.comp is None:
                return
            if 388 <= x < 500 and y < 56:
                try:
                    key()
                except Notice as exc:
                    self.note = str(exc)
                    return
                self.begin('speaking', speech_pcm, self.comp['speech'])
        elif self.view == 'demo':
            if self.demo is None:
                return
            if 412 <= y < 470:
                if 18 <= x < 318:
                    self.demo_index = (self.demo_index + 1) % len(self.demo)
                elif 428 <= x < 622:
                    self.stop = True

    # ---- 绘制
    def draw_exit(self, canvas):
        R = self.R
        R.rect(canvas, 510, 0, 130, 60, R.c['exit'])
        R.font('f26')
        R.text(canvas, 510 + (130 - R.width('退出')) // 2, 14, '退出', R.c['white'])

    def draw_scan(self, canvas, label, verdict, prev=None, demo=False):
        R = self.R
        c = R.c
        # 顶栏：商品名 + 品类（让开右上角退出按钮）
        R.font('f26')
        cat = label.get('category') or ''
        cat_w = (R.width(cat) + 24) if cat else 0
        name_max = 500 - cat_w - 30
        R.text(canvas, 20, 12, R.fit(label['name'], name_max), c['text'])
        if cat:
            cx = 500 - cat_w
            R.rect(canvas, cx, 14, cat_w, 30, c['chip'])
            R.font('f18')
            R.text(canvas, cx + 12, 19, cat, c['chip_text'])
        # 结论色带
        color = R.level_color.get(verdict['level'], c['dim'])
        R.rect(canvas, 0, 64, W, 104, color)
        R.font('f48')
        R.center(canvas, 88, verdict['headline'], c['white'] if verdict['level'] == 'red' else c['ink'])
        # 理由行
        y = 180
        R.font('f26')
        for line in verdict['lines'][:3]:
            bcol = R.level_color.get(line['level'], c['dim'])
            R.rect(canvas, 20, y + 11, 12, 12, bcol)
            for part in R.wrap(line['text'], 568):
                if y > 300:
                    break
                R.text(canvas, 44, y, part, c['text'])
                y += 38
            if y > 300:
                break
            y += 2
        # 营养数值条
        n = label['nutrition']
        chips = []
        if 'sugar_g' in n:
            chips.append(('糖', '%s g/100g' % _fmt(n['sugar_g'])))
        if 'sodium_mg' in n:
            chips.append(('钠', '%s mg/100g' % _fmt(n['sodium_mg'])))
        if 'energy_kj' in n:
            chips.append(('能量', '%s kJ/100g' % _fmt(n['energy_kj'])))
        elif 'protein_g' in n:
            chips.append(('蛋白质', '%s g/100g' % _fmt(n['protein_g'])))
        if chips:
            gap = 12
            cw = (W - 40 - gap * (len(chips) - 1)) // len(chips)
            cy = 318
            for i, (k, v) in enumerate(chips[:3]):
                x = 20 + i * (cw + gap)
                R.rect(canvas, x, cy, cw, 52, c['panel'])
                R.font('f18')
                R.text(canvas, x + 12, cy + 5, k, c['muted'])
                R.font('f26')
                R.text(canvas, x + 12, cy + 24, v, c['text'])
        # 免责声明 + 状态提示
        R.font('f18')
        R.text(canvas, 20, 380, '仅供参考，以包装标示为准', c['faint'])
        shown = ('离线样例 %d/%d · 不上传' % (self.demo_index + 1, len(self.demo))
                 if demo and self.demo else self.note)
        if shown:
            R.text(canvas, max(20, 620 - R.width(shown)), 380, R.fit(shown, 360), c['muted'])
        # 底部按钮
        by, bh = 412, 58
        if demo:
            R.button(canvas, 18, by, 300, bh, '下一屏', c['red'], c['white'])
            R.button(canvas, 428, by, 194, bh, '退出', c['panel'], c['text'])
        else:
            key_ok = key_available()
            R.button(canvas, 18, by, 150, bh, '朗读', c['red'] if key_ok else c['dim'], c['white'])
            if prev is not None:
                R.button(canvas, 178, by, 240, bh, '对比上一件', c['panel'], c['text'])
                R.button(canvas, 428, by, 194, bh, '退出', c['panel'], c['text'])
            else:
                R.button(canvas, 428, by, 194, bh, '退出', c['panel'], c['text'])
        self.draw_exit(canvas)

    def draw_compare(self, canvas, a, va, b, vb, comp):
        R = self.R
        c = R.c
        R.font('f26')
        R.text(canvas, 20, 12, '两款对比', c['text'])
        R.button(canvas, 388, 6, 112, 48, '朗读', c['red'], c['white'], font='f18')
        self.draw_exit(canvas)
        col_w = 290
        for i, (lab, v) in enumerate(((a, va), (b, vb))):
            x = 20 if i == 0 else W - 20 - col_w
            R.rect(canvas, x, 70, 14, 14, c['blue'] if i == 0 else c['purple'])
            R.font('f26')
            R.text(canvas, x + 22, 62, R.fit(lab['name'], col_w - 96), c['text'])
            tag = {'red': '不建议', 'yellow': '适量', 'green': '可以买'}[v['level']]
            R.font('f18')
            tw = R.width(tag) + 18
            tx = x + col_w - tw
            R.rect(canvas, tx, 64, tw, 26, R.level_color[v['level']])
            R.text(canvas, tx + 9, 68, tag, c['white'] if v['level'] == 'red' else c['ink'])
        y = 102
        for row in comp['rows']:
            R.font('f18')
            R.text(canvas, 20, y, row['label'], c['muted'])
            bar_y = y + 22
            for side in ('a', 'b'):
                txt = row[side + '_text']
                ratio = row[side + '_bar']
                track_x, track_w = 96, 392
                bar_w = max(6, int(track_w * ratio))
                better = row.get('better') == side
                bcol = (c['blue'] if side == 'a' else c['purple']) if better else c['dim']
                R.rect(canvas, track_x, bar_y, track_w, 24, c['track'])
                R.rect(canvas, track_x, bar_y, bar_w, 24, bcol)
                R.font('f18')
                R.text(canvas, track_x + track_w + 10, bar_y + 3, txt, c['text'] if better or not row.get('better') else c['muted'])
                if better:
                    R.text(canvas, track_x + 8, bar_y + 3, '更优', c['white'])
                bar_y += 30
            y = bar_y + 6
        # 底部建议色带
        band_y = 392
        if comp['winner'] in ('a', 'b'):
            wl, wv = (a, va) if comp['winner'] == 'a' else (b, vb)
            color = R.level_color[wv['level']]
            R.rect(canvas, 0, band_y, W, H - band_y, color)
            txt = '选 %s · %s' % (wl['name'], comp['reason'])
            R.font('f26')
            while R.width(txt) > W - 40 and len(txt) > 6:
                txt = txt[:-2] + '…'
            R.center(canvas, band_y + 26, txt, c['white'] if wv['level'] == 'red' else c['ink'])
        else:
            R.rect(canvas, 0, band_y, W, H - band_y, c['panel'])
            R.font('f26')
            R.center(canvas, band_y + 26, '两款差不多，按口味选', c['text'])
        if self.note:
            R.font('f18')
            R.text(canvas, 20, 374, R.fit(self.note, 600), c['muted'])

    def draw(self, image, frame):
        R = self.R
        c = R.c
        if self.view == 'preview':
            canvas = image.Image(W, H, image.Format.FMT_RGB888, bg=c['ink'])
            if frame is not None:
                canvas.draw_image(0, 0, frame)
            R.rect(canvas, 0, 380, W, 100, c['ink'])
            R.font('f18')
            R.text(canvas, 18, 386, R.fit(self.note, 600), c['muted'])
            R.button(canvas, 18, 412, 384, 56, '拍一张' if self.ready else '正在取景…',
                     c['red'] if self.ready else c['dim'], c['white'])
            R.button(canvas, 414, 412, 208, 56, '示例', c['panel'], c['text'])
            self.draw_exit(canvas)
            return canvas
        canvas = image.Image(W, H, image.Format.FMT_RGB888, bg=c['bg'])
        if self.busy == 'asking':
            R.font('f48')
            R.center(canvas, 180, '正在看配料表…', c['text'])
            R.font('f26')
            R.center(canvas, 250, '先读标签，再看包装', c['muted'])
            return canvas
        if self.view == 'frozen':
            if self.review is not None:
                canvas.draw_image(144, 36, self.review)
            R.font('f18')
            R.text(canvas, 18, 356, R.fit(self.note, 604), c['muted'])
            if self.cam is not None:
                R.button(canvas, 18, 396, 150, 62, '重拍', c['exit'], c['white'])
                R.button(canvas, 178, 396, 444, 62, '识别这件', c['red'] if self.busy is None else c['dim'], c['white'])
            else:
                R.button(canvas, 18, 396, 604, 62, '重新识别' if self.busy is None else '请稍等…',
                         c['red'] if self.busy is None else c['dim'], c['white'])
            self.draw_exit(canvas)
            return canvas
        if self.view == 'result' and self.result is not None:
            self.draw_scan(canvas, self.result['label'], self.result['verdict'], prev=self.prev)
            return canvas
        if self.view == 'compare' and self.comp is not None and self.prev is not None and self.result is not None:
            self.draw_compare(canvas, self.prev['label'], self.prev['verdict'],
                              self.result['label'], self.result['verdict'], self.comp)
            return canvas
        if self.view == 'demo' and self.demo:
            sc = self.demo[self.demo_index]
            if sc['type'] == 'scan':
                self.draw_scan(canvas, sc['label'], sc['verdict'], prev=None, demo=True)
            else:
                self.draw_compare(canvas, sc['a'], sc['va'], sc['b'], sc['vb'], sc['comp'])
            return canvas
        return canvas

    # ---- 主循环
    def run(self):
        from maix import app, camera, display, image, touchscreen
        screen = touch = None
        try:
            load_fonts(image)
            self.R = Renderer(image)
            try:
                self.cam = camera.Camera(640, 480, image.Format.FMT_RGB888)
            except Exception:
                self.cam = None
                self.note = '相机未就绪，可点「示例」离线体验'
            screen = display.Display()
            touch = touchscreen.TouchScreen()
            if (screen.width(), screen.height()) != (640, 480):
                raise Notice('本应用需要 640 × 480 横屏')
            start = last_frame = time.monotonic()
            frame = None
            while not app.need_exit() and not self.stop:
                self.advance()
                now = time.monotonic()
                if self.view == 'preview':
                    if self.cam is not None:
                        try:
                            item = self.cam.read(block=False)
                            if item is not None:
                                frame = item.copy()
                                last_frame = now
                                del item
                            if now - last_frame > 5:
                                raise TimeoutError()
                            self.ready = frame is not None and now - start > 1.2
                        except Exception:
                            self.ready = False
                            self.note = '没有收到相机画面，请退出后重试'
                self.touch(*touch.read(), frame=frame)
                if self.view != 'preview':
                    frame = None
                if not self.stop:
                    canvas = self.draw(image, frame)
                    save_debug_image(canvas, 'screen_%s.jpg' % self.view)
                    screen.show(canvas)
                time.sleep(0.045)
        finally:
            if self.player is not None and self.player.poll() is None:
                self.player.kill()
                self.player.wait()
            for obj in (self.cam, touch, screen):
                if obj is not None:
                    with contextlib.suppress(Exception):
                        obj.close()


def probe():
    """离线自检：用内置样例渲染全部界面，存成调试图片后退出（不碰相机和网络）。"""
    from maix import image
    load_fonts(image)
    R = Renderer(image)
    screens = demo_screens()
    names = []
    for i, sc in enumerate(screens):
        s = Shopper()
        s.R = R
        s.view = 'demo'
        s.note = ''
        s.demo = screens
        s.demo_index = i
        canvas = s.draw(image, None)
        name = 'probe_%02d_%s.jpg' % (i, sc['type'])
        save_debug_image(canvas, name)
        names.append(name)
    s = Shopper()
    s.R = R
    s.view = 'preview'
    s.ready = False
    s.note = '取景不会上传照片'
    save_debug_image(s.draw(image, None), 'probe_99_preview.jpg')
    print('PROBE OK screens=%d' % len(names))


def stop_on_timeout(signum, current_frame):
    raise SystemExit(128 + signum)


def main():
    if PROBE:
        probe()
        return
    signal.signal(signal.SIGTERM, stop_on_timeout)
    try:
        with in_use():
            Shopper().run()
    except Notice as exc:
        print(str(exc))
        raise SystemExit(2) from None
    except Exception as exc:
        print('pinecam_shopper 提前结束，类型', type(exc).__name__)
        raise SystemExit(1)


if __name__ == '__main__':
    main()