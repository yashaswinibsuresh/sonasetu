"""Number-safe weight capture from speech or text.

Speech recognisers still mishear numbers (about 19% word error rate on Indic
speech even for the best models), and one wrong digit is a money error. So:
  1. Extraction is constrained to a weight grammar (number, unit, purity). The
     LLM is never asked to "understand" a weight.
  2. Every value is read back digit by digit in the speaker's language, the way
     pilots read back clearances, and nothing is recorded until the speaker says yes.

Handles: digits, Devanagari and Kannada numerals, romanised Hindi and Kannada
number words, Devanagari Hindi number words, units g / mg / tola / pavan, and
purity as karat or as touch (916).
"""
from __future__ import annotations

import re
from decimal import Decimal

from ..kernel.units import KARAT_PPT, UNIT_MG

DIGIT_TR = str.maketrans("०१२३४५६७८९೦೧೨೩೪೫೬೭೮೯", "01234567890123456789")

HI = {"shunya": 0, "zero": 0, "ek": 1, "do": 2, "teen": 3, "tin": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
      "chhe": 6, "chhah": 6, "che": 6, "saat": 7, "sat": 7, "aath": 8, "ath": 8, "nau": 9, "das": 10, "gyarah": 11,
      "barah": 12, "baarah": 12, "terah": 13, "chaudah": 14, "pandrah": 15, "solah": 16, "satrah": 17,
      "atharah": 18, "athara": 18, "unnis": 19, "bees": 20, "bis": 20, "ikkis": 21, "baais": 22, "bais": 22,
      "teis": 23, "chaubis": 24, "pachchis": 25, "pachis": 25, "tees": 30, "chalis": 40, "chaalis": 40,
      "pachas": 50, "pachaas": 50, "saath": 60, "sattar": 70, "assi": 80, "nabbe": 90, "sau": 100, "hazaar": 1000,
      "hazar": 1000, "dedh": 1.5, "dhai": 2.5, "aadha": 0.5,
      # Devanagari
      "शून्य": 0, "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5, "छह": 6, "सात": 7, "आठ": 8, "नौ": 9,
      "दस": 10, "बीस": 20, "बाईस": 22, "अठारह": 18, "तीस": 30, "चालीस": 40, "पचास": 50, "साठ": 60, "सत्तर": 70,
      "अस्सी": 80, "नब्बे": 90, "सौ": 100, "हज़ार": 1000, "हजार": 1000}
KN = {"sonne": 0, "ondu": 1, "eradu": 2, "mooru": 3, "muru": 3, "naalku": 4, "nalku": 4, "aidu": 5, "aaru": 6,
      "elu": 7, "entu": 8, "ombattu": 9, "hattu": 10, "hannondu": 11, "hanneradu": 12, "hadinentu": 18,
      "ippattu": 20, "ippattheradu": 22, "ippatteradu": 22, "muvattu": 30, "nalavattu": 40, "aivattu": 50,
      "aravattu": 60, "eppattu": 70, "embattu": 80, "tombattu": 90, "nooru": 100, "nuru": 100, "innooru": 200,
      "munnooru": 300, "saavira": 1000, "savira": 1000,
      "ಒಂದು": 1, "ಎರಡು": 2, "ಮೂರು": 3, "ನಾಲ್ಕು": 4, "ಐದು": 5, "ಹತ್ತು": 10, "ಇಪ್ಪತ್ತು": 20, "ನೂರು": 100}
EN = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
      "ten": 10, "eighteen": 18, "twenty": 20, "twenty-two": 22, "thirty": 30, "forty": 40, "fifty": 50,
      "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000}
WORDS = {**EN, **HI, **KN}
POINT = {"point", "dashamlav", "दशमलव", "bindu", "ಬಿಂದು", "."}
UNIT_WORDS = {"g": "g", "gm": "g", "gms": "g", "gram": "g", "grams": "g", "graam": "g", "ग्राम": "g", "ಗ್ರಾಂ": "g",
              "mg": "mg", "milligram": "mg", "milligrams": "mg", "मिलीग्राम": "mg",
              "tola": "tola", "tole": "tola", "तोला": "tola", "pavan": "pavan", "pawan": "pavan", "sovereign": "pavan",
              "ಪವನ್": "pavan"}
KARAT_WORDS = {"carat", "karat", "kt", "k", "ct", "कैरेट", "ಕ್ಯಾರೆಟ್", "touch", "tanch", "tunch"}

DIGIT_NAMES = {
    "en": ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"],
    "hi": ["shunya", "ek", "do", "teen", "chaar", "paanch", "chhe", "saat", "aath", "nau"],
    "kn": ["sonne", "ondu", "eradu", "mooru", "naalku", "aidu", "aaru", "elu", "entu", "ombattu"],
}
POINT_NAME = {"en": "point", "hi": "point", "kn": "point"}
UNIT_NAME = {"en": {"g": "grams"}, "hi": {"g": "gram"}, "kn": {"g": "gram"}}
ASK = {"en": "Is that right? Say yes or no.", "hi": "Sahi hai? Haan ya nahi boliye.",
       "kn": "Sari ideya? Houdu athava illa heli."}


def _tokens(text: str) -> list[str]:
    t = text.translate(DIGIT_TR).lower()
    t = re.sub(r"(\d)\s*(g|gm|gms|mg|kt|k)\b", r"\1 \2", t)
    return re.findall(r"\d+(?:\.\d+)?|[\wऀ-ॿಀ-೿-]+|\.", t)


def _words_to_number(ws: list[str]) -> Decimal | None:
    """Spoken number words to a value. Handles 'ek sau do', 'nooru eradu', 'dedh sau'."""
    total, cur, seen = Decimal(0), Decimal(0), False
    for w in ws:
        if re.fullmatch(r"\d+(?:\.\d+)?", w):
            cur += Decimal(w)
            seen = True
            continue
        v = WORDS.get(w)
        if v is None:
            continue
        seen = True
        v = Decimal(str(v))
        if v == 100:
            cur = (cur or 1) * 100
        elif v == 1000:
            total += (cur or 1) * 1000
            cur = Decimal(0)
        elif v in (200, 300):
            cur += v
        else:
            cur += v
    return total + cur if seen else None


def parse_weight(text: str, default_unit: str = "g") -> dict:
    toks = _tokens(text)
    result = {"text": text, "value_mg": None, "unit": None, "ppt": None, "parts": {}}
    # purity first: "<n> carat" or a touch like 916 / 22k
    for i, t in enumerate(toks):
        if t in KARAT_WORDS and i > 0:
            back = []
            j = i - 1
            while j >= 0 and (toks[j] in WORDS or re.fullmatch(r"\d+", toks[j])) and len(back) < 3:
                back.insert(0, toks[j])
                j -= 1
            n = _words_to_number(back)
            if n is not None:
                n = int(n)
                result["ppt"] = KARAT_PPT.get(n) if n <= 24 else n if 300 <= n <= 1000 else None
                result["parts"]["purity_words"] = back + [t]
                toks = toks[:j + 1] + toks[i + 1:]
                break
    if result["ppt"] is None:
        for i, t in enumerate(toks):
            if t in ("916", "875", "833", "750", "999", "995", "585"):
                result["ppt"] = int(t)
                toks = toks[:i] + toks[i + 1:]
                break
    # weight: number (with optional point part) followed by a unit; optional "x gram y mg"
    unit_idx = [i for i, t in enumerate(toks) if t in UNIT_WORDS]
    total_mg = 0
    used = False
    start = 0
    for ui in unit_idx:
        unit = UNIT_WORDS[toks[ui]]
        seg = toks[start:ui]
        if not seg:
            start = ui + 1
            continue
        if any(s in POINT for s in seg):
            k = next(i for i, s in enumerate(seg) if s in POINT)
            whole = _words_to_number(seg[:k]) or Decimal(0)
            frac_digits = []
            for s in seg[k + 1:]:
                if re.fullmatch(r"\d+", s):
                    frac_digits.append(s)
                elif s in WORDS and WORDS[s] < 10:
                    frac_digits.append(str(int(WORDS[s])))
            val = Decimal(f"{int(whole)}.{''.join(frac_digits) or '0'}")
        else:
            val = _words_to_number(seg)
        if val is None:
            start = ui + 1
            continue
        total_mg += int((val * UNIT_MG[unit]).to_integral_value())
        result["unit"] = result["unit"] or unit
        used = True
        start = ui + 1
    if not used:
        val = _words_to_number(toks)
        if val is not None:
            total_mg = int((val * UNIT_MG[default_unit]).to_integral_value())
            result["unit"] = default_unit
            used = True
    result["value_mg"] = total_mg if used else None
    result["confidence"] = "needs_readback" if used else "not_understood"
    return result


def readback(value_mg: int, ppt: int | None, lang: str = "en") -> str:
    lang = lang if lang in DIGIT_NAMES else "en"
    g, mg = divmod(value_mg, 1000)
    names = DIGIT_NAMES[lang]
    whole = " ".join(names[int(c)] for c in str(g))
    frac = " ".join(names[int(c)] for c in f"{mg:03d}")
    s = f"{whole} {POINT_NAME[lang]} {frac} {UNIT_NAME[lang]['g']}"
    if ppt:
        s += f", {' '.join(names[int(c)] for c in str(ppt))} touch"
    return f"{s} ({value_mg / 1000:.3f} g{', ' + str(ppt) if ppt else ''}). {ASK[lang]}"


YES = {"haan", "ha", "haa", "yes", "ok", "sahi", "houdu", "howdu", "hoon", "हाँ", "हां", "ಹೌದು", "correct", "theek"}
NO = {"nahi", "nahin", "no", "illa", "galat", "नहीं", "ಇಲ್ಲ", "wrong"}


def yes_no(text: str) -> bool | None:
    toks = set(_tokens(text))
    if toks & NO:
        return False
    if toks & YES:
        return True
    return None
