"""AI 回答／觀察的內容檢查：數值出處、禁用字詞、宣告利率「非保證」註記；供問答、AI 觀察與 Demo 快取共用。

檢查只確認「數字與用語」是否對得上來源，不判斷語意是否正確，通過後仍須人工複核。

一、數值（number_issues）
1. 嚴格：百分比、百分點／基點、帶小數／千分位／萬元單位／幣別的金額、1,000 以上的整數。
   必須以「數值相等」出現在被引用證據的原文、章節、標題、版本、來源日期，或該證據對應的
   結構化利率／投保規則；不接受四捨五入。利差另可由被引用的宣告利率相減得到。
2. 檢查：年月（民國、西元互通）、日期、年份、年齡、年期與「第 N 年」。
3. 寬鬆：其他小整數（條列編號、「3 家」、條號、頁碼、天數等）；證據 ID 與商品代碼不當成數字。
4. 使用者問題自己提到的數字：年月、年齡、年期可以覆述；嚴格數字只有在否定語境
   （例如「依據未載明 9%」）才能覆述，避免模型順著問題附和。
5. 商品歸屬（ownership_issues）：能明確判斷屬於哪個商品的百分比與年齡，還須出現在該商品（或沒有商品
   關聯）的被引用證據，避免把甲商品的利率說成乙商品的。歸屬不明（「分別為」、先寫數值再寫商品、
   比較語氣、否定語氣）一律不判斷，寧可漏判也不誤擋。
6. 年期歸屬（term_issues）：年齡須符合該年期的投保規則，百分比須符合證據中該年期的數值；
   只攔「正好是另一個年期的數值」的對調，商品或年期不明時不判斷。
7. 名目（label_issues）：把預定利率的數值說成增值回饋分享金屬內容錯誤。
二、禁用字詞（forbidden_issues）：FORBIDDEN_TERMS 為明確清單；同一分句內有否定或免責語
   （不是、並非、無法、不提供…）才放行，「非常、不僅、無疑、而是」等不算否定。
三、非保證註記（ensure_rate_note）：提到宣告利率數值卻沒有「非保證」且「可能調整」時，由程式補上
   固定註記 RATE_NOTE，不攔截整則回答、也不改動任何數字與原句（Demo 穩定優先，且註記本身恆為真）。
   把宣告利率說成保證則屬內容錯誤，由 guarantee_issues 攔截。提到增值回饋分享金同樣補 BONUS_NOTE。
四、保證解約金（surrender_guarantee_issues）：被引用證據沒有標示保證時，不得把解約金或現金價值稱為保證。

外部套件：無。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from itertools import combinations
import re
from typing import Any, Iterable

from services.c_rerank import product_aliases

RATE_NOTE = "（非保證，可能調整）"
ASSUMED_NOTE = "（非保證試算）"
BONUS = "增值回饋分享金"
BONUS_NOTE = "（增值回饋分享金非保證。）"

# ---------------------------------------------------------------------------
# 文字正規化
# ---------------------------------------------------------------------------
_CHAR_MAP = str.maketrans("０１２３４５６７８９％．～〜－–—−／：", "0123456789%.~~----/:")
_CN_DIGITS = {**{c: i for i, c in enumerate("零一二三四五六七八九")}, "〇": 0, "兩": 2}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_CHARS = "零〇一二兩三四五六七八九十百千萬"
_CN_NUMBER = f"([{_CN_CHARS}]+(?:點[零〇一二三四五六七八九]+)?)"


def cn_to_int(text: str) -> int | None:
    """中文數字（萬以內組合）→ 整數；無法解讀時回傳 None。"""
    total = section = digit = 0
    for char in text:
        if char in _CN_DIGITS:
            digit = digit * 10 + _CN_DIGITS[char] if digit else _CN_DIGITS[char]
        elif char in _CN_UNITS:
            section += (digit or 1) * _CN_UNITS[char]
            digit = 0
        elif char == "萬":
            total += ((section + digit) or 1) * 10000
            section = digit = 0
        else:
            return None
    return total + section + digit


def _cn_decimal(match: re.Match) -> str:
    whole, _, fraction = match.group(1).partition("點")
    number = cn_to_int(whole)
    if number is None:
        return match.group(0)
    return f"{number}." + "".join(str(_CN_DIGITS[c]) for c in fraction) if fraction else str(number)


def normalize(text: str) -> str:
    """全形轉半形，並把「百分之四點三五」「七十四歲」「六年期」等中文數值改寫成阿拉伯數字。"""
    text = re.sub(r"(?<=[０-９])，(?=[０-９]{3}(?![０-９]))", ",", text or "").translate(_CHAR_MAP)
    text = re.sub(rf"百分之\s*{_CN_NUMBER}", lambda m: _cn_decimal(m) + "%", text)
    text = re.sub(r"百分之\s*(\d+(?:\.\d+)?)", r"\1%", text)
    text = re.sub(rf"{_CN_NUMBER}(?=\s*%)", _cn_decimal, text)
    text = re.sub(r"([零〇一二兩三四五六七八九十]+點[零〇一二三四五六七八九]+)(?=\s*(?:萬|個?百分點|美元|元|歲))",
                  _cn_decimal, text)
    text = re.sub(rf"([{_CN_CHARS}]{{2,}})(?=\s*(?:足?歲|月|美元|美金|元))", _cn_decimal, text)
    text = re.sub(rf"([{_CN_CHARS}]+)(?=\s*年(?:期|繳))", _cn_decimal, text)
    return re.sub(rf"(?<=第)([{_CN_CHARS}]+)(?=\s*個?(?:保單)?年)", _cn_decimal, text)


# ---------------------------------------------------------------------------
# 數值擷取
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Number:
    kind: str          # percent、point（百分點／基點，value 已換算成百分點）、amount、age、term、month、date、year、int
    value: Any         # Decimal；month 為 (年或 None, 月)、date 為 (年, 月, 日)、year 為西元年
    start: int
    end: int
    raw: str


_DATE_CN = re.compile(r"(?<![\d.,])(民國\s*)?(\d{2,4})()\s*年\s*(\d{1,2})\s*月(?:\s*(\d{1,2})\s*日)?")
_DATE_SEP = re.compile(r"(?<![\d.,])(民國\s*)?(\d{2,4})\s*([/.-])\s*(\d{1,2})(?:\s*\3\s*(\d{1,2}))?(?!\d|[.,]\d|\s*%)")
_YEAR = re.compile(r"(?<![\d.,])(?:民國\s*(\d{2,3})\s*年|((?:19|20)\d\d)\s*年|(1\d\d)\s*年(?!期|繳))")
_MONTH = re.compile(r"(?<![\d.,])(\d{1,2})\s*月")
_NUM = re.compile(r"(?<![\d.])(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?")
_RANGE = r"\s*(?:~|-|至|到)\s*"
_SCALES = {"萬": Decimal(10000), "億": Decimal(100000000), "千": Decimal(1000), "仟": Decimal(1000)}
_MONEY = r"(?:美元|美金|新臺幣|新台幣|元|USD)"


def _parse_date(match: re.Match) -> tuple[str, tuple] | None:
    # 不檢查月份是否合法：「14 月」應被視為找不到出處的月份，而不是略過。
    roc, year_text, sep, month_text, day_text = match.groups()
    year, month = int(year_text), int(month_text)
    day = int(day_text) if day_text else None
    if roc or 100 <= year <= 199:
        if not roc and sep in (".", "-") and day is None:
            return None  # 115.11、115-11 可能是小數或範圍
        year += 1911
    elif not 1900 <= year <= 2100:
        return None
    return ("date", (year, month, day)) if day else ("month", (year, month))


def extract_numbers(text: str) -> list[Number]:
    """擷取文字中的數值；text 須先經 normalize()。"""
    found: list[Number] = []
    buffer = list(text)

    def take(kind, value, match):
        found.append(Number(kind, value, match.start(), match.end(), match.group(0).strip()))
        buffer[match.start():match.end()] = " " * (match.end() - match.start())

    for pattern in (_DATE_CN, _DATE_SEP):
        for match in pattern.finditer("".join(buffer)):
            parsed = _parse_date(match)
            if parsed:
                take(*parsed, match)
    for match in _YEAR.finditer("".join(buffer)):
        roc = match.group(1) or match.group(3)
        take("year", int(roc) + 1911 if roc else int(match.group(2)), match)
    for match in _MONTH.finditer("".join(buffer)):
        take("month", (None, int(match.group(1))), match)
    masked = "".join(buffer)
    for match in _NUM.finditer(masked):
        raw, after, before = match.group(0), masked[match.end():], masked[:match.start()]
        value = Decimal(raw.replace(",", ""))
        scale = re.match(r"\s*([萬億千仟])", after)
        unit = after[scale.end():] if scale else after
        if re.match(rf"\s*%|{_RANGE}\d+(?:\.\d+)?\s*%", after):
            kind = "percent"
        elif re.match(r"\s*個?百分點", after):
            kind = "point"
        elif re.match(r"\s*(?:個?基點|bps?(?![A-Za-z]))", after, re.I):
            kind, value = "point", value / 100
        elif scale:
            kind, value = "amount", value * _SCALES[scale.group(1)]
        elif "," in raw or "." in raw or re.match(rf"\s*{_MONEY}", unit) or re.search(r"(?:\$|USD)\s*$", before):
            kind = "amount"
        elif (re.match(rf"\s*足?歲|\s*足?歲?{_RANGE}(?:滿|未滿)?\d+\s*足?歲", after)
              or re.search(rf"年齡(?:限制|範圍)?\s*(?:為|:|是|介於|自|從)?\s*(?:\d+\s*歲?{_RANGE})?$", before)):
            kind = "age"
        elif (re.match(r"\s*年(?:期|繳)", after)
              or (re.search(r"第\s*$", before) and re.match(r"\s*個?(?:保單)?年", after))
              or re.search(r"(?:年度末|年期\s*[:為])\s*$", before)):
            kind = "term"
        else:
            kind = "amount" if value >= 1000 else "int"
        found.append(Number(kind, value, match.start(), match.end(), raw))
    return sorted(found, key=lambda n: n.start)


# ---------------------------------------------------------------------------
# 允許的數值來源
# ---------------------------------------------------------------------------
# 英文字開頭且含數字的代號（E14、U09R0、doc_x_p004_006）；後面接小數、千分位或 % 者視為數值，不遮蔽。
_CODE = re.compile(r"(?<![A-Za-z0-9_])(?=[A-Za-z_])[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*(?![A-Za-z0-9_]|[.,]\d|\s*%)")


@dataclass
class Source:
    percents: set = field(default_factory=set)
    plain: set = field(default_factory=set)      # 金額與沒有單位的數字
    ages: set = field(default_factory=set)
    integers: set = field(default_factory=set)   # 所有整數（供年期等寬鬆比對）
    months: set = field(default_factory=set)
    dates: set = field(default_factory=set)
    years: set = field(default_factory=set)
    rates: list = field(default_factory=list)    # 宣告利率數值（供利差核對）
    tokens: set = field(default_factory=set)     # 證據 ID、商品代碼等含數字的代號

    def add_text(self, text: str | None) -> None:
        if not text:
            return
        text = normalize(text)
        self.tokens.update(token.lower() for token in _CODE.findall(text))
        for number in extract_numbers(text):
            if number.kind in ("percent", "point"):
                self.percents.add(number.value)
            elif number.kind == "age":
                self.ages.add(number.value)
            elif number.kind in ("amount", "int"):
                self.plain.add(number.value)
            elif number.kind == "month":
                self.add_month(*number.value)
            elif number.kind == "date":
                self.add_month(*number.value[:2])
                self.dates.add(number.value)
            elif number.kind == "year":
                self.years.add(number.value)
            if isinstance(number.value, Decimal) and number.value == number.value.to_integral_value():
                self.integers.add(int(number.value))
        for run in re.findall(f"[{_CN_CHARS}]+", text):
            value = cn_to_int(run)
            if value is not None:
                self.integers.add(value)

    def add_month(self, year: int | None, month: int) -> None:
        self.months.add((year, month))
        if year:
            self.months.add((None, month))
            self.years.add(year)

    def add_rate(self, rate: dict[str, Any]) -> None:
        year, month = (int(part) for part in rate["period_month"].split("-"))
        self.add_month(year, month)
        for key in ("effective_from", "effective_to", "applicable_conditions"):
            self.add_text(rate.get(key))
        if rate.get("rate_percent") is not None:
            value = Decimal(str(rate["rate_percent"]))
            self.percents.add(value)
            self.rates.append(value)

    def add_rule(self, rule: dict[str, Any]) -> None:
        for key in ("min_issue_age", "max_issue_age"):
            if rule.get(key) is not None:
                self.ages.add(Decimal(rule[key]))
        if rule.get("payment_term_years") is not None:
            self.integers.add(int(rule["payment_term_years"]))
        self.add_text(rule.get("conditions"))


def build_source(dataset: dict[str, Any], evidence_ids: Iterable[str],
                 product_ids: Iterable[str] = (), owners: set[str] | None = None) -> Source:
    """被引用證據的文字與其對應的結構化資料；product_ids 另納入這些商品的全部利率與投保規則。

    owners 有值時只取這些商品（或沒有商品關聯）的證據與這些商品的結構化資料。
    """
    cited, products = set(evidence_ids), set(product_ids)
    source = Source()
    for item in dataset.get("evidence", []):
        source.tokens.add(item["evidence_id"].lower())
        linked = set(item.get("product_ids") or [])
        if item["evidence_id"] in cited and (owners is None or not linked or linked & owners):
            for key in ("excerpt", "section", "source_title", "document_version", "source_date"):
                source.add_text(item.get(key))
    for rate in dataset.get("rates", []):
        if owners is not None and rate.get("product_id") not in owners:
            continue
        if rate.get("product_id") in products or cited & set(rate.get("evidence_ids") or []):
            source.add_rate(rate)
    for product in dataset.get("products", []):
        for text in (product.get("product_name"), product["product_id"]):
            source.tokens.update(token.lower() for token in _CODE.findall(normalize(text or "")))
        if owners is not None and product["product_id"] not in owners:
            continue
        for rule in product.get("eligibility_rules") or []:
            if product["product_id"] in products or cited & set(rule.get("evidence_ids") or []):
                source.add_rule(rule)
    return source


# ---------------------------------------------------------------------------
# 數值檢查
# ---------------------------------------------------------------------------
_LIST_MARK = re.compile(
    r"(?m)^[ \t]*(?:[-*•][ \t]*)?\d{1,2}[.、)）](?=\s*[^\d\s])"
    r"|[(（]\d{1,2}[)）](?=\s*[^\d\s%歲年月])|(?<=[:;。\s])\d\.(?=\s+[^\d\s])")
_DIFF_NOUN = re.compile(r"(?:相差|利差|差距|差異|差額|落差|升幅|降幅|漲幅|跌幅|只差|僅差|差了|差約)[^\d，。；]{0,10}$")
_DIFF_VERB = re.compile(
    r"(?:(?:高出|高了|低了|多出|少了|增加|減少|上升|下降|調升|調降|上調|下調|提高|調高|調低|升|降|領先|落後)"
    r"(?:幅度)?(?:約|僅|達|共|了)?|(?<![最較偏新更])(?:高|低|多|少)(?:約)?)\s*$")
_LEVEL_LEAD = re.compile(r"(?:至|到|於|由|從)\s*$")
_NEGATION = re.compile(r"未|沒有|並無|查無|無法|不足|不符|不一致|不是|並非|不存在|不能")
_KIND_LABELS = {"percent": "百分比", "point": "利差", "amount": "數值", "age": "年齡", "term": "年期",
                "month": "月份", "date": "日期", "year": "年份"}
_KIND_UNITS = {"percent": "%", "point": "（百分點／基點）", "age": " 歲", "term": " 年"}


def is_difference(text: str, number: Number) -> bool:
    """數字是否為「利差／升降幅度」而非利率水準。"""
    if number.kind == "point":
        return True
    before, after = text[:number.start], text[number.end:]
    if re.match(r"\s*%?\s*[的之]?(?:利差|差距|差異|差額|落差)", after):
        return True
    if _DIFF_NOUN.search(before):
        return not _LEVEL_LEAD.search(before) or bool(re.search(r"(?:利差|差距|差異|差額|落差)[^，。；\d]{0,6}$", before))
    return bool(_DIFF_VERB.search(before))


def _span(text: str, start: int, end: int, marks: str) -> str:
    left = max(text.rfind(mark, 0, start) for mark in marks) + 1
    right = min((pos for pos in (text.find(mark, end) for mark in marks) if pos != -1), default=len(text))
    return text[left:right]


def _mask(text: str, source: Source) -> str:
    """遮蔽已知代號與條列編號，保持字元位置不變。"""
    def blank(match):
        return " " * len(match.group(0))
    text = _CODE.sub(lambda m: blank(m) if m.group(0).lower() in source.tokens else m.group(0), text)
    return _LIST_MARK.sub(blank, text)


def _in_source(number: Number, source: Source, text: str) -> bool:
    value = number.value
    if number.kind in ("percent", "point"):
        if value in source.percents or (value % 1 and value in source.plain):
            return True
        return is_difference(text, number) and value in {abs(a - b) for a, b in combinations(source.rates, 2)}
    if number.kind == "amount":
        fractional = value != value.to_integral_value()
        return (value in source.plain or (fractional and value in source.percents)
                or (not fractional and 1900 <= value <= 2100 and int(value) in source.years))
    if number.kind == "age":
        return value in source.ages or value in source.plain
    if number.kind == "term":
        return int(value) in source.integers
    if number.kind in ("month", "date", "year"):
        return value in {"month": source.months, "date": source.dates, "year": source.years}[number.kind]
    return True


def number_issues(text: str, source: Source, query: str = "", *, skip_percent: bool = False) -> list[str]:
    """回傳找不到出處的數值說明；空清單代表通過。"""
    text = _mask(normalize(text), source)
    asked = Source()
    asked.add_text(query)
    issues = []
    for number in extract_numbers(text):
        if skip_percent and number.kind in ("percent", "point"):
            continue
        if _in_source(number, source, text):
            continue
        if _in_source(number, asked, text):
            strict = number.kind in ("percent", "point", "amount")
            # 題目的年月若與利率數值同句，仍須有出處，避免把別月的數字說成題目那個月。
            if number.kind in ("month", "date", "year") and "%" in _span(text, number.start, number.end, "。！？\n；"):
                strict = True
            if not strict or _NEGATION.search(_span(text, number.start, number.end, "，。！？\n；")):
                continue
        issues.append(f"{_KIND_LABELS[number.kind]} {number.raw}{_KIND_UNITS.get(number.kind, '')}")
    return list(dict.fromkeys(issues))


# ---------------------------------------------------------------------------
# 數值的商品歸屬
# ---------------------------------------------------------------------------
_GENERIC_ALIASES = {"台灣", "臺灣", "中國", "全球", "第一", "國際"}  # 單獨出現時多半不是指公司
_CLAUSE = re.compile(r"，|,(?!\d)")
_COMPARED = re.compile(
    r"(?:低於|高於|大於|小於|多於|少於|優於|不及|不到|超過|未達|相較|相比|比|對|等於|相同|異於|不同於)[^，\d]{0,6}$")
_OTHERS = re.compile(r"其他|其它|其餘|其次|另[一外兩二]|相對|相較|相比|各家|各公司|同業|市場|[兩二三]家|兩者|三者|[前後]者|最[高低]|除了?")
_PAIRED = re.compile(r"分別|各為|依序|均為|皆為|介於")


def _mentions(text: str, aliases: dict[str, set[str]]) -> list[set[str]]:
    """文字中提到的商品（每組為一個別名對應的商品集合）；較具體者優先，公司名不與其商品重複計算。"""
    found: dict[str, set[str]] = {}
    for pid, names in aliases.items():
        for name in names - _GENERIC_ALIASES:
            if name in text:
                found.setdefault(name, set()).add(pid)
    groups = {frozenset(ids) for ids in found.values()}
    return [set(ids) for ids in groups if not any(other < ids for other in groups)]


def _owned_numbers(text: str, names: str, aliases: dict[str, set[str]]) -> Iterable[tuple[Number, set[str]]]:
    """(百分比或年齡, 所屬商品)；只回傳歸屬明確者。names 與 text 等長，供比對商品名稱。"""
    numbers = [n for n in extract_numbers(text) if n.kind in ("percent", "age")]
    for sentence in re.finditer(r"[^。！？\n；;]+", text):
        inside = [n for n in numbers if sentence.start() <= n.start < sentence.end()]
        spoken = names[sentence.start():sentence.end()]
        whole = _mentions(spoken, aliases)
        # 「4.35%（美利大運）」「4.35% 的是美利大運」：先值後名，歸屬方向不明，整句不判斷。
        tails = [re.match(r"\s*[%歲]?\s*(?:[（(]|[的之是為屬|])[^，。；\d]{0,10}", names[n.end:sentence.end()]) for n in inside]
        if not whole or _PAIRED.search(spoken) or any(t and _mentions(t.group(0), aliases) for t in tails):
            continue
        bounds = [0, *(m.end() for m in _CLAUSE.finditer(spoken)), len(spoken)]
        for left, right in zip(bounds, bounds[1:]):
            start, end = sentence.start() + left, sentence.start() + right
            clause = names[start:end]
            in_clause = _mentions(clause, aliases)
            if _NEGATION.search(clause):
                continue
            # 分句沒有商品名稱時，只有整句僅談一個商品才沿用；有名稱時一律以數字「前面」的名稱為準。
            owner = whole[0] if not in_clause and len(whole) == 1 and not _OTHERS.search(spoken) else None
            position = start
            for number in (n for n in inside if start <= n.start < end):
                before = names[position:number.start]
                named = _mentions(before, aliases)
                if named:
                    owner = named[0] if len(named) == 1 else None
                elif _OTHERS.search(before):
                    owner = None
                position = number.end
                compared = _COMPARED.search(before)  # 「超美利低於 4.35%」：數字是比較對象
                if compared and not _mentions(compared.group(0), aliases):
                    owner = None
                if owner and not is_difference(text, number):
                    yield number, owner


def ownership_issues(text: str, dataset: dict[str, Any], evidence_ids: Iterable[str], query: str = "") -> list[str]:
    """歸屬明確的百分比與年齡須出現在該商品被引用的證據；應在 number_issues 通過後使用。"""
    cited = list(evidence_ids)
    text = normalize(text)
    names = text.lower()  # 商品代碼仍可辨識；證據 ID 內的代碼不算提到商品
    for item in dataset.get("evidence", []):
        eid = item["evidence_id"].lower()
        names = names.replace(eid, " " * len(eid))
    asked = Source()
    asked.add_text(query)
    labels = {p["product_id"]: p.get("product_name") or p["product_id"] for p in dataset.get("products", [])}
    sources: dict[frozenset, Source] = {}
    issues = []
    for number, owner in _owned_numbers(_mask(text, build_source(dataset, cited)), names, product_aliases(dataset)):
        key = frozenset(owner)
        if key not in sources:
            sources[key] = build_source(dataset, cited, owners=owner)
        if _in_source(number, sources[key], text) or (number.kind == "age" and number.value in asked.ages):
            continue
        issues.append(f"{_KIND_LABELS[number.kind]} {number.raw}{_KIND_UNITS[number.kind]}"
                      f" 不在「{'／'.join(labels[pid] for pid in sorted(owner))}」被引用的證據")
    return list(dict.fromkeys(issues))


# ---------------------------------------------------------------------------
# 年期歸屬與名目
# ---------------------------------------------------------------------------
_TERM_GROUP = re.compile(r"(?<![\d.])\d{1,2}(?:\s*年?\s*(?:/|、|及|和|與|或)\s*\d{1,2})*\s*年\s*(?:期|繳)")
_AFTER_VALUE = re.compile(r"\s*(?:%|足?歲)?\s*[（(]\s*")


def _values_by_term(text: str) -> list[tuple[Number, frozenset]]:
    """(百分比或年齡, 所屬年期)；取同一分號段內數字前最近的一組年期，或緊接數字後括號內的年期。"""
    result = []
    for segment in re.finditer(r"[^。！？\n；;]+", text):
        groups = [(m.start() + segment.start(), m.end() + segment.start(),
                   frozenset(int(v) for v in re.findall(r"\d+", m.group(0))))
                  for m in _TERM_GROUP.finditer(segment.group(0))]
        values = [n for n in extract_numbers(text)
                  if n.kind in ("percent", "age") and segment.start() <= n.start < segment.end()]
        trailing: dict[int, int] = {}  # 年期位置 → 所屬數字位置
        for value in values:
            lead = _AFTER_VALUE.match(text, value.end)
            if lead:
                trailing.update({start: value.start for start, _, _ in groups if start == lead.end()})
        position, current = segment.start(), frozenset()
        for value in values:
            own = [terms for start, _, terms in groups if trailing.get(start) == value.start]
            between = [terms for start, end, terms in groups
                       if start not in trailing and position <= start and end <= value.start]
            current = frozenset().union(*between) if between else current
            terms = own[0] if own else current
            if terms:
                result.append((value, terms))
            position = value.end
    return result


def term_issues(text: str, dataset: dict[str, Any], evidence_ids: Iterable[str], query: str = "") -> list[str]:
    """年齡或百分比正好是同商品「另一個年期」的數值時回報；無法判斷商品或年期時不判斷。"""
    cited = set(evidence_ids)
    text = normalize(text)
    evidence = [e for e in dataset.get("evidence", []) if e["evidence_id"] in cited]
    single = {pid for e in evidence for pid in e.get("product_ids") or []}
    names = text.lower()
    for item in evidence:
        names = names.replace(item["evidence_id"].lower(), " " * len(item["evidence_id"]))
    owners = {number.start: owner for number, owner in
              _owned_numbers(_mask(text, build_source(dataset, cited)), names, product_aliases(dataset))}
    asked = Source()
    asked.add_text(query)
    rules = {p["product_id"]: p.get("eligibility_rules") or [] for p in dataset.get("products", [])}
    issues = []
    for number, terms in _values_by_term(text):
        owner = owners.get(number.start) or single
        sentence = _span(text, number.start, number.end, "。！？\n")
        clause = _span(text, number.start, number.end, "，。！？\n；")
        if (len(owner) != 1 or _PAIRED.search(sentence) or re.search(r"另[一外]|其他|其它", clause)
                or _NEGATION.search(clause) or is_difference(text, number)):
            continue
        pid = next(iter(owner))
        by_term: dict[int, set] = {}
        if number.kind == "age":
            if number.value in asked.ages:
                continue
            for rule in rules.get(pid, []):
                bounds = {Decimal(rule[k]) for k in ("min_issue_age", "max_issue_age") if rule.get(k) is not None}
                by_term.setdefault(rule.get("payment_term_years"), set()).update(bounds)
        else:
            for item in evidence:
                if pid in (item.get("product_ids") or []):
                    for value, value_terms in _values_by_term(normalize(item.get("excerpt") or "")):
                        if value.kind == "percent":
                            for term in value_terms:
                                by_term.setdefault(term, set()).add(value.value)
        if not terms & set(by_term) or any(number.value in by_term.get(t, set()) for t in terms):
            continue
        if any(number.value in values for t, values in by_term.items() if t not in terms):
            shown = "、".join(str(t) for t in sorted(terms))
            issues.append(f"{_KIND_LABELS[number.kind]} {number.raw}{_KIND_UNITS[number.kind]} 不屬於 {shown} 年期")
    return list(dict.fromkeys(issues))


_RATE_LABEL = re.compile(r"預定利率|宣告利率|增值回饋分享金|折扣|(?:貸款|借款)利率")
_BONUS_AFTER = re.compile(rf"\s*%\s*(?:的|之)?\s*{BONUS}")


def _is_bonus_value(text: str, number: Number) -> bool:
    """百分比最近的名目是增值回饋分享金。"""
    if _BONUS_AFTER.match(text, number.end):
        return True
    start = max(text.rfind(mark, 0, number.start) for mark in "。！？\n") + 1
    labels = list(_RATE_LABEL.finditer(text, start, number.start))
    return bool(labels) and labels[-1].group(0) == BONUS


def label_issues(text: str, dataset: dict[str, Any], evidence_ids: Iterable[str]) -> list[str]:
    """稱為增值回饋分享金的百分比，須有證據以此名目列出該值，且該證據章節不是預定利率。"""
    cited, text = set(evidence_ids), normalize(text)
    supported: set = set()
    for item in dataset.get("evidence", []):
        if item["evidence_id"] in cited and "預定利率" not in (item.get("section") or ""):
            excerpt = normalize(item.get("excerpt") or "")
            supported |= {n.value for n in extract_numbers(excerpt)
                          if n.kind == "percent" and _is_bonus_value(excerpt, n)}
    issues = []
    for number in extract_numbers(text):
        if (number.kind == "percent" and _is_bonus_value(text, number) and number.value not in supported
                and not _NEGATION.search(_span(text, number.start, number.end, "，。！？\n；"))):
            issues.append(f"將 {number.raw}% 稱為{BONUS}，被引用的證據未以此名目列示")
    return list(dict.fromkeys(issues))


# ---------------------------------------------------------------------------
# 禁用字詞
# ---------------------------------------------------------------------------
FORBIDDEN_TERMS = (
    "報酬率", "投報率", "保證報酬", "保證收益", "保證獲利", "穩賺", "零風險", "無風險(?!利率)",
    "最好", "最佳", "最優(?!體)", "最划算", "最值得", "首選", "推薦", "必買", "值得(?:購買|投保|買)",
    "建議(?:您|客戶|優先)*(?:投保|購買|選擇|買)", "排名第",
)
_FORBIDDEN = re.compile("|".join(FORBIDDEN_TERMS))
_FAKE_NEGATION = re.compile(
    r"不可否認|不能不|不得不|不可不|不是不|並不是不|非常|無疑|毫無疑問|無庸置疑|不僅|不只|不但|不單|不妨|不愧")
_NEGATOR = re.compile(
    r"不是|並非|並不|非|不代表|不等於|不等同|不構成|不得|不可|不應|不宜|不會|不做|不作|不予|不對|不涉及|不提供|不屬"
    r"|無法|不能|無從|沒有|未提供|未給|未作|未做|不保證|無意|避免|請勿|切勿|禁止")
_NEGATION_END = re.compile(r"而是|但|卻|反而|只是")
_AFTER_NEGATION = re.compile(r"^[^，。；！？\n]{0,16}?(?:無法|不能|不足以|無從|不予|不做|不作)")


def forbidden_issues(text: str, names: Iterable[str | None] = ()) -> list[str]:
    """回傳未在否定／免責語境中使用的禁用字詞；names 為商品名稱等固定名稱，不視為用語。"""
    for name in names:
        if name:
            text = text.replace(name, " ")
    issues = []
    for match in _FORBIDDEN.finditer(text):
        start = max(text.rfind(mark, 0, match.start()) for mark in "，,。；！？\n:：") + 1
        before = _FAKE_NEGATION.sub("　", text[start:match.start()])
        negators = list(_NEGATOR.finditer(before))
        negated = bool(negators) and not _NEGATION_END.search(before[negators[-1].end():])
        if not negated and not _AFTER_NEGATION.match(text[match.end():]):
            issues.append(match.group(0))
    return list(dict.fromkeys(issues))


# ---------------------------------------------------------------------------
# 宣告利率：非保證註記
# ---------------------------------------------------------------------------
_NON_GUARANTEED = re.compile(r"(?:非|不|未|無|無法|不是|並非|並不|不屬|不具|不代表|不等於|不等同|是否)(?:為|是|屬於|屬|具)?\s*保證")
_MAY_CHANGE = re.compile(
    r"(?:可能|會|得|隨時|機動)[^，。；]{0,6}(?:調整|變動|改變|異動|變更|不同)|(?:隨|依)[^，。；]{0,12}(?:調整|變動)"
    r"|(?:調整|變動)[的之]?可能|浮動")
_GUARANTEE_CLAIM = re.compile(
    r"(?:為|是|屬|屬於|享|享有|有|提供)\s*保證(?!解約|現金|身故|保單|給付|金額|期間|值|價值|續保)|保證不變|固定不變")


def _has_rate_value(text: str) -> bool:
    text = normalize(text)
    return any(n.kind == "percent" for n in extract_numbers(text)) or bool(
        re.search(r"宣告利率[^，。；\d]{0,10}\d+\.\d+", text))


def has_rate_note(text: str, *, assumed: bool = False) -> bool:
    plain = text.replace("利率變動型", "").replace("是否", "")
    return bool(_NON_GUARANTEED.search(plain)) and (assumed or bool(_MAY_CHANGE.search(plain)))


def _assumed_only(text: str) -> bool:
    mentions = [m.start() for m in re.finditer("宣告利率", text)]
    return bool(mentions) and all("假設" in text[max(0, pos - 8):pos] for pos in mentions)


def _with_note(block: str, note: str) -> str:
    """註記加在句末標點之前，其餘逐字保留。"""
    body = block.rstrip()
    ending = re.search(r"[。！？!?；;：:]+$", body)
    cut = ending.start() if ending else len(body)
    return block[:cut] + note + block[cut:]


def _note_for(block: str) -> str | None:
    """此句需要補上的註記；不需要時回傳 None。"""
    if "宣告利率" not in block or not _has_rate_value(block):
        return None
    assumed = _assumed_only(block)
    return None if has_rate_note(block, assumed=assumed) else (ASSUMED_NOTE if assumed else RATE_NOTE)


def _sentences(line: str) -> list[str]:
    """依句末標點切句；句點後緊接的括號併入前一句。串接後等於原文。"""
    return [part for part in re.split(r"(?<=[。！？])(?![。！？」』）)】]|\s*[（(])", line) if part] or [line]


def ensure_rate_note(text: str) -> str:
    """為缺少註記的宣告利率數值補上固定註記；其餘文字與數字逐字保留，重複套用結果不變。"""
    lines = text.split("\n")
    result: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        items = []
        if line.rstrip().endswith(("：", ":")):  # 「三家宣告利率如下：」＋條列視為同一段
            while index < len(lines) and lines[index].strip():
                items.append(lines[index])
                index += 1
        if not items:
            result.append("".join(_with_note(s, note) if (note := _note_for(s)) else s for s in _sentences(line)))
            continue
        if "宣告利率" in line:
            assumed = _assumed_only(line)
            bare = any(_has_rate_value(item) and not has_rate_note(item, assumed=assumed) for item in items)
            if bare and not has_rate_note(line, assumed=assumed):
                line = _with_note(line, ASSUMED_NOTE if assumed else RATE_NOTE)
            result.extend([line, *items])
        else:
            result.append(line)
            result.extend(_with_note(item, note) if (note := _note_for(item)) else item for item in items)
    noted = "\n".join(result)
    if ("宣告利率" in noted and _has_rate_value(noted)
            and not has_rate_note(noted, assumed=_assumed_only(noted))):  # 表格或跨句敘述的保底
        noted = noted.rstrip() + "\n（宣告利率非保證，可能調整。）"
    mentions = [s for line in noted.split("\n") for s in _sentences(line) if BONUS in s]
    if mentions and not any(_NON_GUARANTEED.search(s) for s in mentions):
        noted = noted.rstrip() + "\n" + BONUS_NOTE
    return noted


def guarantee_issues(text: str) -> list[str]:
    """把宣告利率說成保證屬內容錯誤，不能靠補註記掩蓋。"""
    for sentence in (s for line in text.split("\n") for s in _sentences(line)):
        if "宣告利率" not in sentence:
            continue
        sentence = _NON_GUARANTEED.sub("　", sentence)
        for match in _GUARANTEE_CLAIM.finditer(sentence):
            if not re.search(r"(?:不是|並非|非|不會|不代表|未(?!來)|沒有|無法)[^，。；]{0,4}$", sentence[:match.start()]):
                return ["將宣告利率描述為保證或固定不變"]
    return []


_SURRENDER = r"(?:解約金|現金價值)"
_SURRENDER_CLAIM = re.compile(
    rf"保證(?:的|之)?[^，。；！？\n\d]{{0,6}}{_SURRENDER}|{_SURRENDER}[^，。；！？\n]{{0,24}}(?:為|是|屬於?|有|受)\s*保證"
    rf"|{_SURRENDER}\s*[（(]\s*保證")
_UNCLEAR_GUARANTEE = re.compile(r"(?:未|沒有|並無|無法|並非|不是|不代表|不等於|是否)[^，。；！？\n]{0,12}保證")


def surrender_guarantee_issues(text: str, dataset: dict[str, Any], evidence_ids: Iterable[str]) -> list[str]:
    """被引用證據（原文或章節）沒有把解約金標示為保證時，回答不得自行稱為保證。"""
    cited = set(evidence_ids)
    for item in dataset.get("evidence", []):
        if item["evidence_id"] in cited:
            for part in (item.get("excerpt"), item.get("section")):
                if _SURRENDER_CLAIM.search(_NON_GUARANTEED.sub("　", part or "")):
                    return []
    for sentence in (s for line in text.split("\n") for s in _sentences(line)):
        sentence = _NON_GUARANTEED.sub("　", sentence)
        # 「原文未標示為保證解約金」是正確說明
        if _SURRENDER_CLAIM.search(sentence) and not _UNCLEAR_GUARANTEE.search(sentence):
            return ["將解約金或現金價值稱為保證，被引用的證據未如此標示"]
    return []


def meaning_issues(text: str, dataset: dict[str, Any], evidence_ids: Iterable[str], query: str = "") -> list[str]:
    """年期、名目與保證性質的檢查；問答與 AI 觀察共用。"""
    cited = list(evidence_ids)
    return (term_issues(text, dataset, cited, query) + label_issues(text, dataset, cited)
            + surrender_guarantee_issues(text, dataset, cited))


# ---------------------------------------------------------------------------
# 問答：整合檢查
# ---------------------------------------------------------------------------
def answer_issues(answer: str, dataset: dict[str, Any], citations: Iterable[str], query: str = "") -> list[str]:
    """問答回答的內容檢查；回傳中文原因，空清單代表通過。"""
    reasons, citations = [], list(citations)
    numbers = number_issues(answer, build_source(dataset, citations), query)
    if numbers:
        reasons.append("回答中的" + "、".join(numbers) + "未出現在被引用的證據")
    else:
        owners = ownership_issues(answer, dataset, citations, query)
        if owners:
            reasons.append("回答中的" + "；".join(owners))
    meanings = meaning_issues(answer, dataset, citations, query)
    if meanings:
        reasons.append("回答" + "；".join(meanings))
    terms = forbidden_issues(answer, [p.get("product_name") for p in dataset.get("products", [])])
    if terms:
        reasons.append("回答使用禁用字詞：" + "、".join(terms))
    return reasons + [f"回答{reason}" for reason in guarantee_issues(answer)]


# ---------------------------------------------------------------------------
# AI 觀察：宣告利率依商品與月份核對
# ---------------------------------------------------------------------------
_OTHER_RATES = ("假設", "預定利率", "增值回饋", "折扣", "貸款利率", "借款利率", "責任準備金")
_LATEST = re.compile(r"最新|目前|當月|本月|現行")
_PRIOR_LEAD = re.compile(r"(?:由|從|自|原|先前|前期|之前)(?:原本|原先|先前|前期|的|為)*\s*$")


def _month_key(value: tuple, available: Iterable[str]) -> str:
    """(年, 月) → YYYY-MM；沒有年份時取快照中該月份最近的一年，查不到回傳 unknown。"""
    year, month = value[:2]
    if year:
        return f"{year:04d}-{month:02d}"
    return max((m for m in available if m.endswith(f"-{month:02d}")), default="unknown")


def _mentioned_month(text: str, number: Number, numbers: list[Number], available: set[str]) -> str | None:
    """數字所屬月份：緊接括號內的月份 > 最近的前文月份；「最新／目前」或沒有月份則回傳 None。"""
    months = [n for n in numbers if n.kind in ("month", "date")]
    for item in months:
        if item.start > number.end and re.fullmatch(r"\s*%?\s*[（(]\s*", text[number.end:item.start]):
            return _month_key(item.value, available)
    previous = [n for n in months if n.end <= number.start]
    latest = [m.start() for m in _LATEST.finditer(text[:number.start])]
    if not previous or (latest and latest[-1] > previous[-1].start):
        return None
    return _month_key(previous[-1].value, available)


def _candidates(text: str, number: Number, pids: list[str], aliases: dict[str, set[str]]) -> list[str]:
    """數字所屬商品：同一分句最近且相鄰的商品名稱優先，否則為分句內提到的商品，再否則為全部關聯商品。"""
    start = max(text.rfind(mark, 0, number.start) for mark in "，。；\n") + 1
    clause = text[start:number.start].lower()
    owners: dict[str, set[str]] = {}
    for pid, names in aliases.items():
        for name in names:
            if name in clause:
                owners.setdefault(name, set()).add(pid)
    # 「富邦美利大運」同時命中公司名與商品名時，只採較具體的商品名。
    owners = {name: ids for name, ids in owners.items() if not any(other < ids for other in owners.values())}
    if not owners:
        return pids
    nearest = max(owners, key=clause.rfind)
    gap = clause[clause.rfind(nearest) + len(nearest):]
    adjacent = len(gap) <= 6 and "%" not in gap and not re.search(r"分別|各為|依序", text)
    matched = owners[nearest] if adjacent else set().union(*owners.values())
    return [pid for pid in pids if pid in matched]


def _classify(text: str, number: Number) -> str:
    """declared（宣告利率）、other（預定利率等其他百分比）或 unknown。"""
    start = max(text.rfind(mark, 0, number.start) for mark in "。\n") + 1
    before = text[start:number.start]
    declared = before.rfind("宣告利率")
    other = max(before.rfind(word) for word in _OTHER_RATES)
    if other >= 0 and (other > declared or "假設" in before[max(0, declared - 8):declared]):
        return "other"
    return "declared" if declared >= 0 or "利率" in text else "unknown"


def _rate_gaps(table: dict[str, dict[str, set]], stated: set[str]) -> set[Decimal]:
    """可核對的利差：跨商品比同月（沒寫月份則各自最新月）；同商品比寫到的月份（不足兩個則任兩月）。"""
    gaps: set[Decimal] = set()
    for first, second in combinations(table.values(), 2):
        pairs = ([(first.get(m, set()), second.get(m, set())) for m in stated] if stated
                 else [(first[max(first)], second[max(second)])])
        gaps |= {abs(a - b) for left, right in pairs for a in left for b in right}
    for by_month in table.values():
        months = [m for m in by_month if m in stated] if len(stated) >= 2 else list(by_month)
        gaps |= {abs(a - b) for left, right in combinations(months, 2)
                 for a in by_month[left] for b in by_month[right]}
    return gaps


def declared_rate_issues(text: str, product_ids: list[str], rates_lookup: dict[str, list[dict]],
                         source: Source, aliases: dict[str, set[str]]) -> list[str]:
    """核對陳述中的百分比：宣告利率對月份與商品、利差對實際差值、其他百分比對被引用證據。"""
    text = normalize(text)
    numbers = extract_numbers(text)
    table: dict[str, dict[str, set[Decimal]]] = {}
    for pid in product_ids:
        for rate in rates_lookup.get(pid, []):
            if rate.get("rate_type", "declared") == "declared" and rate.get("rate_percent") is not None:
                table.setdefault(pid, {}).setdefault(rate["period_month"], set()).add(Decimal(str(rate["rate_percent"])))
    available = {month for by_month in table.values() for month in by_month}
    stated = {_month_key(n.value, available) for n in numbers if n.kind in ("month", "date")}
    issues = []
    for number in numbers:
        if number.kind not in ("percent", "point"):
            continue
        shown = number.raw + _KIND_UNITS[number.kind]
        if is_difference(text, number):
            if number.value not in _rate_gaps(table, stated):
                issues.append(f"陳述中的利差 {shown} 與實際宣告利率相減的結果不符")
            continue
        kind = _classify(text, number)
        if kind != "declared" and number.value in source.percents:
            continue
        if kind == "other":
            issues.append(f"陳述中的百分比 {shown} 未出現在被引用的證據")
            continue
        month = _mentioned_month(text, number, numbers, available)
        prior = _PRIOR_LEAD.search(text[:number.start])  # 「由 4.25% 調升為…」：較早月份的值
        allowed: set[Decimal] = set()
        for pid in _candidates(text, number, product_ids, aliases):
            by_month = table.get(pid, {})
            target = month or max(by_month, default="")
            keys = [key for key in by_month if key < target] if prior else [target]
            for key in keys:
                allowed |= by_month.get(key, set())
        if number.value not in allowed:
            when = f"（{month}）" if month not in (None, "unknown") else "（指定月份無資料）" if month else "（最新月份）"
            issues.append(f"陳述中的宣告利率 {shown} 未在關聯商品的實際利率紀錄中找到吻合值{when}")
    return list(dict.fromkeys(issues))
