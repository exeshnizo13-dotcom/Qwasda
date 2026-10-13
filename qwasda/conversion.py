"""
Layout conversion logic for Qwasda.

Handles scan-code to text conversion for both layouts,
manual switching, and auto-correction target detection.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeAlias

if TYPE_CHECKING:
    from .dicts import DictionaryLoader
    from .learning import LearningManager

# Scan code mappings (physical key position -> character)
SCAN_ENG = {
    0x10: "q",
    0x11: "w",
    0x12: "e",
    0x13: "r",
    0x14: "t",
    0x15: "y",
    0x16: "u",
    0x17: "i",
    0x18: "o",
    0x19: "p",
    0x1E: "a",
    0x1F: "s",
    0x20: "d",
    0x21: "f",
    0x22: "g",
    0x23: "h",
    0x24: "j",
    0x25: "k",
    0x26: "l",
    0x2C: "z",
    0x2D: "x",
    0x2E: "c",
    0x2F: "v",
    0x30: "b",
    0x31: "n",
    0x32: "m",
}

SCAN_UKR = {
    0x29: "'",
    0x10: "й",
    0x11: "ц",
    0x12: "у",
    0x13: "к",
    0x14: "е",
    0x15: "н",
    0x16: "г",
    0x17: "ш",
    0x18: "щ",
    0x19: "з",
    0x1A: "х",
    0x1B: "ї",
    0x1E: "ф",
    0x1F: "і",
    0x20: "в",
    0x21: "а",
    0x22: "п",
    0x23: "р",
    0x24: "о",
    0x25: "л",
    0x26: "д",
    0x27: "ж",
    0x28: "є",
    0x2C: "я",
    0x2D: "ч",
    0x2E: "с",
    0x2F: "м",
    0x30: "и",
    0x31: "т",
    0x32: "ь",
    0x33: "б",
    0x34: "ю",
    0x2B: "ґ",
}

# English chars at Ukrainian letter positions (punctuation keys)
ENG_AT_POS = dict(SCAN_ENG)
ENG_AT_POS.update(
    {
        0x29: "`",
        0x1A: "[",
        0x1B: "]",
        0x27: ";",
        0x28: "'",
        0x33: ",",
        0x34: ".",
        0x2B: "\\",
    }
)

LETTER_SCANS = frozenset(SCAN_UKR.keys()) | frozenset(SCAN_ENG.keys())
# These positions are letters in Ukrainian but punctuation in English.  They
# must stay in the scan buffer until a word boundary tells us which reading is
# intended.
UKRAINIAN_OEM_LETTER_SCANS = frozenset(SCAN_UKR.keys()) - frozenset(SCAN_ENG.keys())

_SHIFTED_ENG_AT_POS = {
    0x29: "~",
    0x1A: "{",
    0x1B: "}",
    0x27: ":",
    0x28: '"',
    0x33: "<",
    0x34: ">",
    0x2B: "|",
}

SCAN_RUS = {
    0x29: "ё", 0x10: "й", 0x11: "ц", 0x12: "у", 0x13: "к", 0x14: "е",
    0x15: "н", 0x16: "г", 0x17: "ш", 0x18: "щ", 0x19: "з", 0x1A: "х", 0x1B: "ъ",
    0x1E: "ф", 0x1F: "ы", 0x20: "в", 0x21: "а", 0x22: "п", 0x23: "р", 0x24: "о",
    0x25: "л", 0x26: "д", 0x27: "ж", 0x28: "э", 0x2C: "я", 0x2D: "ч", 0x2E: "с",
    0x2F: "м", 0x30: "и", 0x31: "т", 0x32: "ь", 0x33: "б", 0x34: "ю",
}

# Valid single-letter words for auto-correction
UK_SINGLE_WORDS = frozenset("аійоуязєбжв")  # а і й о у я з є б ж в
EN_SINGLE_WORDS = frozenset("ai")  # a, i

# Word break keys
WORD_BREAK_VKS = frozenset({0x20, 0x0D, 0x09})  # Space, Enter, Tab
NAV_CLEAR_VKS = frozenset({0x25, 0x26, 0x27, 0x28, 0x1B, 0x24, 0x23, 0x21, 0x22, 0x2E})
OEM_PUNCT_VKS = frozenset(
    {
        0xBA,
        0xBB,
        0xBC,
        0xBD,
        0xBE,
        0xBF,
        0xC0,
        0xDB,
        0xDC,
        0xDD,
        0xDE,
    }
)

# Default thresholds (can be overridden by config)
MIN_AUTOCORRECT_LEN = 2
MIN_EN_TO_UK = 3

Scan = tuple[int, bool]
WordToken: TypeAlias = tuple[Literal["w"], list[Scan]]
SeparatorValue: TypeAlias = int | tuple[int, bool]
SeparatorToken: TypeAlias = tuple[Literal["s"], SeparatorValue]
PhraseToken: TypeAlias = WordToken | SeparatorToken
TextSegment: TypeAlias = tuple[Literal["text"], str]
SeparatorSegment: TypeAlias = tuple[Literal["sep"], SeparatorValue]
PhraseSegment: TypeAlias = TextSegment | SeparatorSegment

WORD_JOINERS = frozenset({"'", "’"})


@dataclass
class ScanBuffer:
    """Buffer of (scan_code, shifted) pairs for current word."""

    scans: list[Scan]

    def __init__(self) -> None:
        self.scans = []

    def add(self, scan: int, shifted: bool) -> None:
        self.scans.append((scan, shifted))

    def pop(self) -> None:
        if self.scans:
            self.scans.pop()

    def clear(self) -> None:
        self.scans.clear()

    def copy(self) -> list[Scan]:
        return list(self.scans)

    def __len__(self) -> int:
        return len(self.scans)

    def __bool__(self) -> bool:
        return bool(self.scans)


def _read_scans(scans: list[Scan], table: dict[int, str]) -> str:
    """Convert scan codes to string using given layout table."""
    out = []
    for sc, shifted in scans:
        ch = table.get(sc, "")
        out.append(ch.upper() if shifted else ch)
    return "".join(out)


def _read_english_scans(scans: list[Scan]) -> str:
    """Read scans in English without turning shifted punctuation into itself."""
    out = []
    for sc, shifted in scans:
        ch = ENG_AT_POS.get(sc, "")
        if shifted:
            ch = _SHIFTED_ENG_AT_POS.get(sc, ch.upper())
        out.append(ch)
    return "".join(out)


def scans_to_ukr(scans: list[Scan]) -> str:
    return _read_scans(scans, SCAN_UKR)


def scans_to_rus(scans: list[Scan]) -> str:
    return _read_scans(scans, SCAN_RUS)


def scans_to_eng(scans: list[Scan]) -> str:
    return _read_english_scans(scans)


def is_word_text(text: str) -> bool:
    """
    Return True for lexical words, including forms with internal apostrophes.

    Apostrophes are allowed only between alphabetic characters, so words like
    "п'ять" and "l'heure" stay whole, while leading/trailing punctuation does not.
    """
    if not text:
        return False

    prev_is_alpha = False
    saw_alpha = False
    pending_joiner = False

    for ch in text:
        if ch.isalpha():
            saw_alpha = True
            prev_is_alpha = True
            pending_joiner = False
            continue
        if ch in WORD_JOINERS and prev_is_alpha:
            prev_is_alpha = False
            pending_joiner = True
            continue
        return False

    return saw_alpha and not pending_joiner


def manual_target(scans: list[Scan], layout: int) -> tuple[str | None, int | None]:
    """
    Manual switch target: read same keys in OTHER layout.
    Returns (converted_text, target_layout) or (None, None).
    """
    from .win32 import LANG_ENGLISH, LANG_RUSSIAN, LANG_UKRAINIAN

    if not scans or layout not in (LANG_UKRAINIAN, LANG_ENGLISH, LANG_RUSSIAN):
        return None, None

    if layout == LANG_UKRAINIAN:
        return scans_to_eng(scans), LANG_ENGLISH
    return scans_to_ukr(scans), LANG_UKRAINIAN


def autocorrect_target(
    scans: list[Scan],
    layout: int,
    dict_loader: DictionaryLoader,
    learning: LearningManager,
    min_autocorrect_len: int,
    min_en_to_uk: int,
    ru_to_uk_enabled: bool = True,
) -> tuple[str | None, int | None]:
    """
    Auto-correction target based on dictionaries.
    Returns (converted_text, target_layout) or (None, None).
    """
    from .win32 import LANG_ENGLISH, LANG_RUSSIAN, LANG_UKRAINIAN

    if not dict_loader.dicts_loaded or not scans:
        return None, None
    if layout not in (LANG_UKRAINIAN, LANG_ENGLISH, LANG_RUSSIAN):
        return None, None

    ukr = scans_to_ukr(scans)
    eng = scans_to_eng(scans)
    ukr_l, eng_l = ukr.lower(), eng.lower()

    if layout == LANG_RUSSIAN:
        if not ru_to_uk_enabled:
            return None, None
        if len(scans) == 1:
            if ukr_l in learning.block_ru:
                return None, None
            if ukr_l in UK_SINGLE_WORDS or ukr_l in learning.force_uk:
                return ukr, LANG_UKRAINIAN
            return None, None
        if len(scans) < min_autocorrect_len or ukr_l in learning.block_ru:
            return None, None
        if ukr_l in learning.force_uk or dict_loader.contains_uk(ukr_l):
            return ukr, LANG_UKRAINIAN
        return None, None

    # Single-letter words: only correct if valid in target layout
    if len(scans) == 1:
        # Shifted OEM keys are punctuation in English (for example ``"``),
        # even though the same physical key can be a Ukrainian letter (``Є``).
        # Treating that punctuation as a one-letter word corrupts search queries
        # when Enter terminates the input.
        if layout == LANG_ENGLISH and scans[0][1] and not eng.isalpha():
            return None, None
        if layout == LANG_UKRAINIAN:
            if ukr_l in learning.block_uk or ukr_l in UK_SINGLE_WORDS:
                return None, None
            if eng_l in EN_SINGLE_WORDS:
                return eng, LANG_ENGLISH
        else:
            if eng_l in learning.block_en or eng_l in EN_SINGLE_WORDS:
                return None, None
            # Learned single-letter targets are usually labels/initials in
            # mixed text, not evidence that a Latin letter is a whole word.
            if ukr_l in UK_SINGLE_WORDS:
                return ukr, LANG_UKRAINIAN
        return None, None

    if len(scans) < min_autocorrect_len:
        return None, None

    if layout == LANG_UKRAINIAN:
        if ukr_l in learning.block_uk:
            return None, None
        if eng_l in learning.force_en:
            return eng, LANG_ENGLISH
        if dict_loader.contains_uk(ukr_l):
            return None, None
        if dict_loader.contains_en(eng_l):
            return eng, LANG_ENGLISH
    else:
        if eng_l in learning.block_en:
            return None, None
        if ukr_l in learning.force_uk:
            return ukr, LANG_UKRAINIAN
        if dict_loader.contains_en(eng_l):
            return None, None
        if len(scans) >= min_en_to_uk and dict_loader.contains_uk(ukr_l):
            return ukr, LANG_UKRAINIAN

    return None, None


def autocorrect_replacement(
    scans: list[Scan],
    layout: int,
    dict_loader: DictionaryLoader,
    learning: LearningManager,
    min_autocorrect_len: int,
    min_en_to_uk: int,
    ru_to_uk_enabled: bool = True,
) -> tuple[str | None, int | None]:
    """
    Return replacement text for an auto-correction at a word boundary.

    Ukrainian OEM-letter positions are ambiguous while the English layout is
    active: ``[nj`` is the word ``хто``, whereas ``hello;`` contains ordinary
    English punctuation.  Prefer the whole scan sequence as one Ukrainian
    word; only split it at those positions when that interpretation fails.
    """
    from .win32 import LANG_ENGLISH, LANG_UKRAINIAN

    converted, target = autocorrect_target(
        scans, layout, dict_loader, learning, min_autocorrect_len, min_en_to_uk, ru_to_uk_enabled
    )
    if converted is not None:
        return converted, target

    has_ukrainian_oem_letter = any(sc in UKRAINIAN_OEM_LETTER_SCANS for sc, _ in scans)
    if layout != LANG_ENGLISH or not has_ukrainian_oem_letter:
        return None, None

    parts: list[str] = []
    word_scans: list[Scan] = []
    corrected = False

    def flush_word() -> None:
        nonlocal corrected
        if not word_scans:
            return
        text, word_target = autocorrect_target(
            word_scans, layout, dict_loader, learning, min_autocorrect_len, min_en_to_uk, ru_to_uk_enabled
        )
        if text is not None and word_target == LANG_UKRAINIAN:
            parts.append(text)
            corrected = True
        else:
            parts.append(scans_to_eng(word_scans))
        word_scans.clear()

    for scan in scans:
        if scan[0] in UKRAINIAN_OEM_LETTER_SCANS:
            flush_word()
            parts.append(scans_to_eng([scan]))
        else:
            word_scans.append(scan)
    flush_word()

    if not corrected:
        return None, None
    return "".join(parts), LANG_UKRAINIAN


def convert_phrase(
    phrase: list[PhraseToken],
    layout: int,
) -> tuple[list[PhraseSegment], int, int] | tuple[None, int, None]:
    """
    Convert entire phrase for manual switch.
    Returns (segments, strip_len, target_layout) or (None, 0, None).
    segments: list of ("text", str) or ("sep", (vk, shifted))
    """
    from .win32 import LANG_ENGLISH, LANG_RUSSIAN, LANG_UKRAINIAN

    if not phrase or layout not in (LANG_UKRAINIAN, LANG_ENGLISH, LANG_RUSSIAN):
        return None, 0, None

    to_eng = layout == LANG_UKRAINIAN
    target = LANG_ENGLISH if to_eng else LANG_UKRAINIAN
    segments: list[PhraseSegment] = []
    strip_len = 0
    has_word = False

    for tok in phrase:
        if tok[0] == "w":
            scans = tok[1]
            if not scans:
                continue
            text = scans_to_eng(scans) if to_eng else scans_to_ukr(scans)
            segments.append(("text", text))
            strip_len += len(scans)
            has_word = True
        else:  # separator
            segments.append(("sep", tok[1]))
            strip_len += 1

    if not has_word:
        return None, 0, None

    return segments, strip_len, target


def manual_phrase_suffix(
    phrase: list[PhraseToken],
    layout: int,
    dict_loader: DictionaryLoader,
    learning: LearningManager,
    min_autocorrect_len: int,
    min_en_to_uk: int,
    ru_to_uk_enabled: bool = True,
) -> list[PhraseToken]:
    """Select the latest manually-convertible word run.

    The final word is always included. Earlier words join only when the
    normal dictionary-based autocorrection confidently identifies them as
    belonging to the opposite layout. Spaces may connect a run; punctuation,
    tabs and ambiguous/unknown words form hard boundaries.
    """
    from .win32 import LANG_ENGLISH, LANG_RUSSIAN, LANG_UKRAINIAN

    if not phrase or layout not in (LANG_UKRAINIAN, LANG_ENGLISH, LANG_RUSSIAN):
        return []

    word_indexes = [
        i for i, tok in enumerate(phrase) if tok[0] == "w" and bool(tok[1])
    ]
    if not word_indexes:
        return []

    # Every trailing token lies between the selected word and the caret.
    # Omitting punctuation/Tab but backspacing the word length deletes the
    # wrong range. These boundaries cannot safely be replayed by this helper.
    for tok in phrase[word_indexes[-1] + 1:]:
        if tok[0] != "s":
            return []
        value = tok[1]
        if (value[0] if isinstance(value, tuple) else value) != 0x20:
            return []

    start = word_indexes[-1]
    target = LANG_ENGLISH if layout == LANG_UKRAINIAN else LANG_UKRAINIAN
    for pos in range(len(word_indexes) - 1, 0, -1):
        current = word_indexes[pos]
        previous = word_indexes[pos - 1]
        if current != previous + 2:
            break
        separator = phrase[previous + 1][1]
        separator_vk = separator[0] if isinstance(separator, tuple) else separator
        if separator_vk != 0x20:
            break
        converted, converted_target = autocorrect_target(
            phrase[previous][1],
            layout,
            dict_loader,
            learning,
            min_autocorrect_len,
            min_en_to_uk,
            ru_to_uk_enabled,
        )
        if converted is None or converted_target != target:
            break
        start = previous

    end = word_indexes[-1] + 1
    while end < len(phrase):
        tok = phrase[end]
        if tok[0] != "s":
            break
        value = tok[1]
        separator_vk = value[0] if isinstance(value, tuple) else value
        if separator_vk != 0x20:
            break
        end += 1

    selected: list[PhraseToken] = []
    for tok in phrase[start:end]:
        if tok[0] == "w":
            selected.append(("w", list(tok[1])))
        else:
            selected.append(("s", tok[1]))
    return selected


def is_word_terminator(vk: int, shifted: bool) -> bool:
    """Check if key is a punctuation terminator that should trigger auto-correct."""
    if vk in OEM_PUNCT_VKS:
        return True
    return 0x30 <= vk <= 0x39 and shifted  # Shift+digit = !@#$%^&*()
