"""Additional written forms for the opt-in published-answers/3 preview rule."""

import re
import unicodedata
from datetime import date

from .answer_rules import (
    NUMBER,
    _QUANTITY_END,
    _leading_operator,
    _matching_text,
    _norm,
    _phrase,
    _numeric_matches,
    _decimal,
    match_reference_answer,
    reference_rule,
)

POLICY = "published-answers/3"
_MONTHS = (
    "january february march april may june july august september october november december".split()
)
_MONTH = "|".join(m + "|" + m[:3] + r"\.?" for m in _MONTHS) + r"|sept\.?"
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
_DATE = re.compile(
    rf"(?<![\w.])(?:{_DAY},?\s+(?:of\s+)?({_MONTH})|({_MONTH})\s+{_DAY})"
    r",?\s+(?:in\s+)?(\d{4})" + _QUANTITY_END
)


_ISO = re.compile(r"(?<![\w.])\d{4}-\d{2}-\d{2}" + _QUANTITY_END)
_MONTH_YEAR = re.compile(rf"\b({_MONTH}),?\s+(\d{{4}})" + _QUANTITY_END)
_YEAR_SPAN = re.compile(r"(?<![\w.,+\-])(\d{4})(?:\s*[-–]\s*|\s+to\s+)(\d{4})" + _QUANTITY_END)


def _years(text):
    for match in _YEAR_SPAN.finditer(text):
        if not _leading_operator(text, match.start()):
            yield match.groups()


def _calendar(value):
    if _ISO.fullmatch(value):
        try:
            d = date.fromisoformat(value)
        except ValueError:
            return None
        return d.year, d.month, d.day
    match = _DATE.fullmatch(value)
    if match:
        day, month, other_month, other_day, year = match.groups()
        day = int(day or other_day)
        month = month or other_month
    else:
        match = _MONTH_YEAR.fullmatch(value)
        if not match:
            return None
        month, year = match.groups()
        day = None
    number = next(i for i, m in enumerate(_MONTHS, 1) if month.startswith(m[:3]))
    year = int(year)
    try:
        date(year, number, 1 if day is None else day)
    except ValueError:
        return None
    return year, number, day


def _dates(text):
    for pattern in (_MONTH_YEAR, _DATE, _ISO):
        for match in pattern.finditer(text):
            yield _calendar(match.group())
    # Only explicit endpoints, never interior days inferred from a span.
    span = rf"{_DAY}\s*[-–—]\s*{_DAY}"
    for match in re.finditer(
        rf"(?<![\w.])(?:{span}\s+({_MONTH})|({_MONTH})\s+{span}),?\s+(\d{{4}})" + _QUANTITY_END,
        text,
    ):
        start, end, month, other, first, last, year = match.groups()
        for day in (start or first, end or last):
            yield _calendar(f"{day} {month or other} {year}")


_SMALL = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_ORDINAL = "zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_MAGNITUDE = r"(?:hundred|thousand|[a-z]+illion|[a-z]+illiard|lakh|lac|crore|arab|kharab)"
_SCALE = rf"(?:{_MAGNITUDE}(?:th)?|percent|per cent|point|dozen|gross)s?\b"
_NEIGHBOR = "|".join(_SMALL + _TENS + _ORDINAL) + r"|" + _SCALE


def _number_word(value):
    n = int(value)
    if n < 20:
        return _SMALL[n]
    return _TENS[n // 10 - 2] + (r"[ -]" + _SMALL[n % 10] if n % 10 else "")


# A denominator may follow the count directly or belong to a mixed number.
_DENOMINATOR = (
    rf"half|halves|quarters?|(?:{'|'.join(_ORDINAL[3:])})s?|"
    rf"(?:{'|'.join(t[:-1] + 'ieth' for t in _TENS)}|{_MAGNITUDE}th)s?"
)
_FRACTION = (
    rf"(?:and[\s-]+)?(?:\d+\s*/\s*\d+|"
    rf"(?:(?:a|\d+|{'|'.join(_SMALL)})[\s-]+)?(?:{_DENOMINATOR}))"
)


def _count(text, word, number, *, ordinal=False):
    for match in re.finditer(rf"\b{word}\b", text):
        before, after = text[: match.start()], text[match.end() :]
        if re.search(
            rf"\b(?:{_NEIGHBOR}|minus|negative|plus|point|\d+)(?:[\s-]+and)?[\s-]+$", before
        ) or re.match(rf"[\s-]+(?:and[\s-]+)?(?:{_NEIGHBOR}|\d+)\b", after):
            continue
        if not ordinal and re.match(rf"[\s-]+{_FRACTION}\b", after):
            continue
        # Retain the same sign, rate and operator guards as literal quantities.
        candidate = before + number + after
        if any(
            m.span(1) == (len(before), len(before) + len(number))
            for m in _numeric_matches(candidate, "")
        ):
            return True
    return False


_UNITS = {
    "km": r"km|kilomet(?:er|re)s?",
    "cm": r"cms?|centimet(?:er|re)s?",
    "mm": r"mm|millimet(?:er|re)s?",
    "m": r"m|met(?:er|re)s?",
    "acre": r"acres?",
    "minute": r"mins?|minutes?",
}


# An unqualified dollar sign uses the benchmark's USD convention. Explicit
# foreign denominations on either side of the amount take precedence.
_FOREIGN = (
    r"\b(?:cad|aud|nzd|hkd|sgd|twd|ntd|jmd|bmd|bsd|bzd|bbd|bnd|fjd|gyd|"
    r"kyd|lrd|nad|sbd|srd|ttd|xcd|zwd|mxn|brl|ars|clp|cop|eur|gbp|jpy|cny|"
    r"rmb|inr|chf|ca|au|nz|hk|sg|nt|canadian|australian|new zealand|hong kong|"
    r"singapore|taiwanese|mexican|jamaican|bahamian|fijian|pesos?|reais|"
    r"bermudian|belizean|barbadian|brunei|guyanese|cayman islands|liberian|"
    r"namibian|solomon islands|surinamese|trinidad and tobago|east caribbean|"
    r"zimbabwean|brazilian|argentine|chilean|colombian|euros?|pounds?|yen|"
    r"yuan|rupees?|swiss francs?)\b"
)


_CURRENCY_GAP = r"[\s:()\[\]–—-]*"
_FOREIGN_BEFORE = re.compile(rf"(?:{_FOREIGN}|\bc\b)(?:\s+dollars?\b)?{_CURRENCY_GAP}$")
_FOREIGN_AFTER = re.compile(rf"(?:\s+dollars?\b)?(?:\s+in\b)?{_CURRENCY_GAP}{_FOREIGN}")


_MONEY = re.compile(r"(?:(thousand|million|billion|trillion) )?(?:usd|dollars?)")


def _money_text(text, unit, scale):
    """Normalize the entire amount once, including redundant currency labels."""
    label = r"(?:usd|(?:us\s+)?dollars?)"
    magnitude = rf"\s+{scale}" if scale else ""

    def convert(match):
        prefix, amount, suffix = match.groups()
        if not prefix and not suffix:
            return match.group()
        before, after = text[: match.start()], text[match.end() :]
        if (
            re.search(r"[€£¥$]\s*$", before)
            or _FOREIGN_BEFORE.search(before)
            or _FOREIGN_AFTER.match(after)
            or re.match(rf"\s*(?:[kmb]\b|{_SCALE})", after)
        ):
            return " currency-mismatch "
        return f"{amount} {unit}"

    return re.sub(
        rf"(?<![\w.,])({label}\s+|(?:us)?\$\s*)?({NUMBER}){magnitude}"
        rf"(?:\s*({label})\b)?(?!\w|[.,]\d)",
        convert,
        text,
    )


def _unit_text(text, unit):
    for pattern in _UNITS.values():
        if re.fullmatch(pattern, unit):
            return re.sub(rf"(?<=\d)\s*-?\s*(?:{pattern})\b", " " + unit, text)
    if unit == "meters above sea level":
        return re.sub(r"(?<=\d)\s*(m|metres?)\)? above sea level\b", " " + unit, text)
    return text


def _words(text):
    if any(c.isalpha() and "LATIN" not in unicodedata.name(c, "") for c in text):
        return text
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return re.sub(r"\bthe\s+", "", plain)


def matches(reference, text, *, derivation=None):
    """Keep historical matches and check one field at a time for equivalent forms."""
    rule = reference_rule(reference, derivation=derivation)
    if rule["kind"] == "numeric_range":
        unit = _norm(rule["unit"])
        money = _MONEY.fullmatch(unit)
        if money:
            return match_reference_answer(
                reference, _money_text(_matching_text(text), unit, money[1]), derivation=derivation
            )
    if rule["kind"] == "literal":
        amount = re.fullmatch(rf"({NUMBER}) ([a-z ]+)", _norm(rule["alternatives"][0]))
        if amount and (money := _MONEY.fullmatch(amount[2])):
            converted = _money_text(_matching_text(text), amount[2], money[1])
            return any(
                _decimal(m[1]) == _decimal(amount[1])
                for m in _numeric_matches(converted, amount[2])
            )
    if match_reference_answer(reference, text, derivation=derivation):
        return True
    value = _matching_text(text)
    if rule["kind"] == "dimensions":
        value = re.sub(r"\bdimensions(?=\d+\s*[x×]\s*\d+)", "dimensions ", value)
        return match_reference_answer(
            reference, _unit_text(value, _norm(rule["unit"])), derivation=derivation
        )
    if rule["kind"] == "numeric_range" and not rule["unit"] and not rule["prefix"]:
        # The same small-count vocabulary applies with or without a tolerance.
        low, high = _decimal(rule["lower"]), _decimal(rule["upper"])
        return any(
            _count(value, _number_word(str(n)), str(n)) for n in range(100) if low <= n <= high
        )
    if "unit" in rule:
        converted = _unit_text(value, _norm(rule["unit"]))
        return converted != value and match_reference_answer(
            reference, converted, derivation=derivation
        )
    return any(_literal(_norm(a), value, text) for a in rule["alternatives"])


def _literal(answer, value, raw):
    target = _calendar(answer)
    if target:
        return any(
            d and (d == target or target[2] is None and d[:2] == target[:2]) for d in _dates(value)
        )
    if re.fullmatch(r"0|[1-9]\d?", answer):
        return _count(value, _number_word(answer), answer)
    ordinal = re.fullmatch(r"(\d+)(?:st|nd|rd|th)(?: place)?\.?", answer)
    if ordinal:
        n = int(ordinal[1])
        return (
            n < 20
            and _count(value, _ORDINAL[n], str(n), ordinal=True)
            or answer.endswith(" place")
            and _phrase(value, answer[:-6])
            or bool(
                re.search(
                    rf"\brank\b[ \t]*[:#|.]?[ \t]*{n}" + _QUANTITY_END,
                    value,
                )
            )
        )
    if re.fullmatch(r"[12]\d{3}", answer):
        if any(end == answer for _, end in _years(value)):
            return True
        return bool(re.match(rf"^- \*\*{answer}\*\*\s+[A-Za-z]", raw))
    years = re.fullmatch(r"(\d{4})(?: to |[-–])(\d{4})", answer)
    if years:
        return years.groups() in _years(value)
    dimensions = re.fullmatch(r"(\d+) x (\d+) in ([a-z]+)", answer)
    if dimensions:
        a, b, unit = dimensions.groups()
        return _phrase(value, f"{a} {unit} by {b} {unit}")
    quantity = re.fullmatch(rf"({NUMBER}) ([a-z ]+)", answer)
    if quantity:
        converted = _unit_text(value, quantity[2])
        return any(
            _decimal(m[1]) == _decimal(quantity[1])
            for m in _numeric_matches(converted, quantity[2])
        )
    former = re.fullmatch(r"(.+, .+) \(formerly (.+, .+)\)", answer)
    if former:
        return any(_phrase(value, name) for name in former.groups())
    if not re.search(r"\d", answer) and len(_words(answer).split()) >= 2:
        return _phrase(_words(value), _words(answer))
    return False
