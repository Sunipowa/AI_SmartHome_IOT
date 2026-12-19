"""
Bộ tiền xử lý & chuẩn hóa câu lệnh tiếng Việt cho Smart Home (dùng thư viện chuẩn).

Xử lý:
1. Chuẩn hóa Unicode (NFC), khoảng trắng thừa, chữ thường.
2. Mở rộng từ viết tắt phổ biến trong nhà thông minh (pk, pn, wc, nvs, bc, đ, q, ktra, kt, ga, ko, k, dc).
3. Sửa lỗi chính tả nhẹ, đảo ký tự ngắn (qaut, quac, cnog, dne, bpe...) và gõ không dấu
   bằng difflib.get_close_matches (ngưỡng 0.78) đối chiếu từ điển từ khóa Smart Home.
"""

import difflib
import re
import unicodedata
from typing import Dict, List, Optional, Tuple

try:
    from rapidfuzz import fuzz as _rf_fuzz
    from rapidfuzz import process as _rf_process
    HAS_RAPIDFUZZ = True
except ImportError:
    _rf_fuzz = None
    _rf_process = None
    HAS_RAPIDFUZZ = False


def strip_accents(text: str) -> str:
    """Bỏ dấu tiếng Việt (kể cả đ -> d) để so khớp câu không dấu / sai dấu."""
    text = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


# ------------------------------------------------------------------------------
# Từ điển từ khóa chuẩn Smart Home (đa âm tiết & đơn âm tiết)
# ------------------------------------------------------------------------------
MULTI_WORD_KEYWORDS: Tuple[str, ...] = (
    "phòng khách",
    "phòng ngủ",
    "phòng tắm",
    "ban công",
    "nhà bếp",
    "cửa trước",
    "khí gas",
    "nhiệt độ",
    "ánh sáng",
    "chuyển động",
    "kiểm tra",
    "cảm biến",
    "trời tối",
    "tối thui",
    "nóng quá",
    "động đất",
    "rung chấn",
    "tắt hết",
    "có trộm",
    "an ninh",
    "đi ngủ",
    "ra ngoài",
    "về nhà",
    "thư giãn",
    "hẹn giờ",
    "lịch hẹn",
)

SINGLE_WORD_KEYWORDS: Tuple[str, ...] = (
    "quạt",
    "đèn",
    "cổng",
    "bếp",
    "sân",
    "bật",
    "tắt",
    "mở",
    "đóng",
    "mức",
    "tăng",
    "giảm",
    "nhiệt",
    "sáng",
    "tối",
    "trời",
    "nóng",
    "trộm",
    "chuyển",
    "động",
    "rung",
    "chấn",
    "đất",
    "giúp",
    "phòng",
    "khách",
    "ngủ",
    "tắm",
    "công",
    "kiểm",
)

# Từ điển mở rộng viết tắt (khớp theo ranh giới từ)
ABBREVIATIONS: Dict[str, str] = {
    "pk": "phòng khách",
    "pn": "phòng ngủ",
    "wc": "phòng tắm",
    "nvs": "phòng tắm",
    "bc": "ban công",
    "đ": "đèn",
    "q": "quạt",
    "ktra": "kiểm tra",
    "kt": "kiểm tra",
    "ga": "khí gas",
    "gas": "khí gas",
    "ko": "không",
    "k": "không",
    "kh": "không",
    "dc": "được",
    "đc": "được",
    "gium": "giúp",
    "giùm": "giúp",
    "dum": "giúp",
    "dùm": "giúp",
    "cb": "cảm biến",
    "sw420": "cảm biến rung",
}

# Các lỗi gõ 3-4 ký tự biến âm thanh cuối (SequenceMatcher dưới 0.78 do quá ngắn)
SHORT_TYPO_OVERRIDES: Dict[str, str] = {
    "quac": "quạt",
    "qauc": "quạt",
    "bep": "bếp",
    "bpe": "bếp",
    "den": "đèn",
    "dne": "đèn",
    "cong": "cổng",
    "cnog": "cổng",
    "quat": "quạt",
    "qaut": "quạt",
}

# Map không dấu -> từ chuẩn có dấu
UNACCENTED_MULTI_MAP: Dict[str, str] = {
    strip_accents(kw): kw for kw in MULTI_WORD_KEYWORDS
}
UNACCENTED_SINGLE_MAP: Dict[str, str] = {
    strip_accents(kw): kw for kw in SINGLE_WORD_KEYWORDS
}
# Thêm các biến thể phổ biến không dấu có thể chuyển thẳng sang từ chuẩn
UNACCENTED_SINGLE_MAP.update(
    {
        "toi": "tôi",
        "nha": "nhà",
        "di": "đi",
        "cho": "cho",
        "khong": "không",
        "duoc": "được",
        "nhiet": "nhiệt",
        "do": "độ",  # chỉ dùng khi ghép cụm; đơn từ "do" không tự sửa
    }
)
# Không ép sửa đơn từ ngắn dễ trùng nghĩa thông thường
_SKIP_SINGLE_EXACT = {"do", "di", "cho", "nha", "toi", "cong", "dat", "troi", "chan"}
_EXACT_SINGLE_LOOKUP: Dict[str, str] = {
    k: v for k, v in UNACCENTED_SINGLE_MAP.items() if k not in _SKIP_SINGLE_EXACT
}
# Giữ riêng "cong" -> "cổng" khi đứng trong ngữ cảnh mở/đóng/nhà hoặc dạng chuẩn
_EXACT_SINGLE_LOOKUP["cong"] = "cổng"

_FUZZY_SINGLE_KEYS: List[str] = [
    strip_accents(kw) for kw in SINGLE_WORD_KEYWORDS
]
_FUZZY_MULTI_KEYS: List[str] = [
    strip_accents(kw) for kw in MULTI_WORD_KEYWORDS
]

FUZZY_CUTOFF = 0.78
_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ]+|[^\w\s]", re.UNICODE)

# Các mẫu khẩu ngữ tiếng Việt tự nhiên (không thay đổi câu gốc, chỉ chuẩn hóa/mở rộng ý định cho AI)
_COLLOQUIAL_INTENT_RULES: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"\b(nha co trom|co trom|co ai o nha|co nguoi la|an ninh trong nha)\b", re.IGNORECASE), "kiểm tra chuyển động phòng khách"),
    (re.compile(r"\b(nha co rung|co rung khong|co dong dat|rung chan)\b", re.IGNORECASE), "kiểm tra rung chấn phòng khách"),
    (re.compile(r"\b(tat het den|tat toan bo den)\b", re.IGNORECASE), "tắt đèn phòng khách"),
)


def _best_fuzzy_match(query: str, choices: List[str], cutoff: float = FUZZY_CUTOFF) -> Optional[str]:
    """Đối khớp mờ ưu tiên rapidfuzz (nhanh & chính xác), tự lùi về difflib nếu chưa cài."""
    if HAS_RAPIDFUZZ and _rf_process is not None and _rf_fuzz is not None:
        res = _rf_process.extractOne(
            query,
            choices,
            scorer=_rf_fuzz.ratio,
            score_cutoff=cutoff * 100.0,
        )
        return res[0] if res else None
    matches = difflib.get_close_matches(query, choices, n=1, cutoff=cutoff)
    return matches[0] if matches else None


def detect_colloquial_intent(text: str) -> Optional[str]:
    """
    Nhận diện nhanh các câu khẩu ngữ tiếng Việt ngắn phổ biến khi người dùng nói tự nhiên
    như 'nóng quá', 'tối thui à', 'nhà có trộm không', 'nhà có rung không', 'tắt hết đèn đi'.
    """
    plain = re.sub(r"\s+", " ", strip_accents(str(text or "")).lower()).strip()
    if not plain:
        return None

    for pattern, canonical in _COLLOQUIAL_INTENT_RULES:
        if pattern.search(plain):
            return canonical

    # Nếu chỉ than "nóng quá" mà chưa chỉ rõ thiết bị -> gợi ý bật quạt bếp/nhà
    if re.search(r"\b(nong qua|oi buc qua|nong buc qua)\b", plain) and not re.search(r"\b(quat|den|cua|cong)\b", plain):
        return "bật quạt nhà bếp mức 70"

    # Nếu chỉ than "tối thui à" / "tối quá" mà chưa chỉ rõ phòng hay lệnh bật -> bật đèn phòng khách
    if re.search(r"\b(toi thui|toi om|toi qua)\b", plain) and not re.search(r"\b(den|quat|bat|tat)\b", plain):
        return "bật đèn phòng khách"

    return None


def _match_transposition(token_plain: str, lookup: Dict[str, str]) -> Optional[str]:
    """Khớp từ bị gõ đảo 2 ký tự liền kề (ví dụ: qaut -> quat, cnog -> cong, bpe -> bep)."""
    if len(token_plain) < 3 or len(token_plain) > 10:
        return None
    for i in range(len(token_plain) - 1):
        swapped = (
            token_plain[:i]
            + token_plain[i + 1]
            + token_plain[i]
            + token_plain[i + 2 :]
        )
        if swapped in lookup:
            return lookup[swapped]
    return None


def _normalize_single_token(token: str, prev_plain: str) -> str:
    """Chuẩn hóa 1 từ đơn: viết tắt -> lỗi ngắn -> khớp không dấu -> difflib (0.78)."""
    if not token or not token[0].isalnum() or token.isdigit():
        return token

    lower = token.lower()
    plain = strip_accents(lower)

    # Tránh biến "khí ga" / "khi gas" thành "khí khí gas"
    if plain in {"ga", "gas"} and prev_plain == "khi":
        return "gas"

    # 1. Mở rộng từ viết tắt
    if lower in ABBREVIATIONS:
        return ABBREVIATIONS[lower]
    if plain in ABBREVIATIONS and lower == plain:
        return ABBREVIATIONS[plain]

    # 2. Nếu từ đã là từ chuẩn có dấu thì giữ nguyên
    if lower in SINGLE_WORD_KEYWORDS:
        return lower

    # 3. Khớp lỗi ngắn / không dấu phổ biến (quac, qaut, cnog, dne, bpe...)
    if plain in SHORT_TYPO_OVERRIDES:
        return SHORT_TYPO_OVERRIDES[plain]
    if plain in _EXACT_SINGLE_LOOKUP:
        return _EXACT_SINGLE_LOOKUP[plain]

    # 4. Đảo 2 ký tự liền kề (chỉ áp dụng với từ điển từ khóa Smart Home)
    transposed = _match_transposition(plain, _EXACT_SINGLE_LOOKUP)
    if transposed:
        return transposed

    # 5. Dùng rapidfuzz (fallback difflib, ngưỡng 0.78) cho từ từ 4 ký tự trở lên
    if len(plain) >= 4:
        matched = _best_fuzzy_match(plain, _FUZZY_SINGLE_KEYS, cutoff=FUZZY_CUTOFF)
        if matched:
            return UNACCENTED_SINGLE_MAP.get(matched, token)

    return lower


def _fix_multi_word_phrases(tokens: List[str]) -> List[str]:
    """Gộp/sửa cụm 2 từ bị sai chính tả (như 'nhet do' -> 'nhiệt độ', 'phong khac' -> 'phòng khách')."""
    result: List[str] = []
    i = 0
    n = len(tokens)
    while i < n:
        if i + 1 < n and tokens[i][0].isalnum() and tokens[i + 1][0].isalnum():
            pair_plain = f"{strip_accents(tokens[i])} {strip_accents(tokens[i + 1])}"
            if pair_plain in UNACCENTED_MULTI_MAP:
                result.append(UNACCENTED_MULTI_MAP[pair_plain])
                i += 2
                continue

            if len(pair_plain) >= 6:
                matched = _best_fuzzy_match(pair_plain, _FUZZY_MULTI_KEYS, cutoff=FUZZY_CUTOFF)
                if matched:
                    result.append(UNACCENTED_MULTI_MAP[matched])
                    i += 2
                    continue

        result.append(tokens[i])
        i += 1
    return result


def normalize_user_input(text: str) -> Dict[str, str]:
    """
    Chuẩn hóa câu lệnh tiếng Việt của người dùng.

    Trả về dict gồm:
    - original: câu gốc sau khi chuẩn hóa khoảng trắng đầu/cuối.
    - normalized: câu đã mở rộng viết tắt và sửa lỗi chính tả nhẹ.
    """
    original = unicodedata.normalize("NFC", str(text or "")).strip()
    if not original:
        return {"original": "", "normalized": ""}

    collapsed = re.sub(r"\s+", " ", original)
    raw_tokens = _TOKEN_RE.findall(collapsed)

    # Bước 1: chuẩn hóa cụm 2 từ trước để tránh sửa nhầm từ ghép (vd: "nhet do" -> "nhiệt độ")
    phrase_fixed_tokens = _fix_multi_word_phrases(raw_tokens)

    # Bước 2: mở rộng viết tắt & sửa chính tả từng từ còn lại
    normalized_parts: List[str] = []
    prev_plain = ""
    for tok in phrase_fixed_tokens:
        if " " in tok:
            # Cụm đa từ đã chuẩn hóa ở bước 1
            normalized_parts.append(tok)
            prev_plain = strip_accents(tok.split()[-1])
            continue

        fixed = _normalize_single_token(tok, prev_plain)
        normalized_parts.append(fixed)
        if tok[0].isalnum():
            prev_plain = strip_accents(fixed.split()[-1])

    # Ghép lại chuỗi sạch (không thêm khoảng trắng trước dấu câu)
    output_chunks: List[str] = []
    for part in normalized_parts:
        if output_chunks and not re.match(r"^[.,!?;:)\]]+$", part):
            output_chunks.append(" ")
        output_chunks.append(part)

    normalized = re.sub(r"\s+", " ", "".join(output_chunks)).strip()
    return {
        "original": original,
        "normalized": normalized,
    }
