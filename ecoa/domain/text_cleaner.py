"""
Text post-processing for Ecoa transcripts.

Whisper output is good but not "ready to paste": it keeps hesitation sounds,
sometimes loops on a word or phrase, re-transcribes the overlap carried between
forced cuts, and is inconsistent about capitalisation and punctuation. The
:class:`TextCleaner` fixes those issues with a small, deterministic pipeline
that relies on nothing but the standard library (``re``), so it is cheap enough
to run on every partial as well as every final.

Pipeline (order matters, each step assumes the previous ones ran):

1. collapse whitespace;
2. remove filler words (pt + en, configurable);
3. collapse immediately repeated n-grams (n = 1..4);
4. strip the overlap duplicated from ``previous``;
5. fix spacing around punctuation and squash duplicated punctuation;
6. capitalise sentence starts and the English pronoun "I";
7. add terminal punctuation (finals only).

Repeat-collapsing policy (documented choice)
--------------------------------------------
Doubling a single word is often legitimate and expressive in both languages
("very very good", "muito muito bom", "that that is"), while tripling it is
almost always a decoder loop or a stutter ("eu eu eu"). Multi-word phrases
repeated back to back ("I think I think", "a gente a gente") are nearly never
intentional in dictation. Therefore:

* n == 1: collapse only runs of **3 or more** identical words;
* n >= 2: collapse runs of **2 or more** identical phrases.

Comparisons are case-insensitive and ignore surrounding punctuation.

Run ``py -m ecoa.domain.text_cleaner`` to execute the self-test.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- defaults

#: Fillers removed wherever they appear as standalone words. Entries ending in
#: "..." only match when written with an ellipsis (e.g. Portuguese "é..." —
#: plain "é" means "is" and must never be removed).
DEFAULT_FILLERS: tuple[str, ...] = (
    # Portuguese hesitations
    "é...", "éé", "ãh", "ã", "ahn", "hã", "hum", "uhm", "ééé",
    # English hesitations
    "uh", "uhh", "umm", "hmm", "mm", "mhm", "er", "erm",
)

#: Fillers that collide with real words in one of the supported languages and
#: are therefore removed only when they are clearly a hesitation: followed by a
#: comma / ellipsis / end of text, or written elongated ("ummm"). The prime
#: example is "um", an English filler but the Portuguese article "a/one"
#: ("eu tenho um carro"). Set ``TextCleaner.language = "en"`` to treat these as
#: ordinary fillers.
DEFAULT_AMBIGUOUS_FILLERS: tuple[str, ...] = ("um", "ah", "eh", "hm")

#: Per-language fillers that are also real words ("tipo" = "type", "este" = "this"), removed
#: only in a clear hesitation context (isolated by commas / sentence start, like the ambiguous
#: list) and only when the utterance is in that language.
LANGUAGE_FILLERS: dict[str, tuple[str, ...]] = {
    "pt": ("tipo", "assim", "então tipo", "sabe"),
    "es": ("este", "eh", "pues", "o sea", "bueno"),
    "en": ("like", "you know", "i mean"),
}
#: Per-language hesitation sounds that are never words: always removed in that language.
LANGUAGE_SOUNDS: dict[str, tuple[str, ...]] = {
    "pt": ("éh", "hã", "ãã"),
    "es": ("ehm", "emm", "mmm"),
    "en": ("uhm", "uh-huh"),
}

#: Portuguese voice phrases that map to emoji characters ("emoji <name>").
#: Matched case-insensitively as standalone "emoji ..." phrases; unknown names
#: stay literal. Longer names come first so "cora??o partido" wins.
EMOJI_PHRASES: dict[str, str] = {
    "cora\u00e7\u00e3o partido": "\U0001F494",
    "coracao partido": "\U0001F494",
    "polegar para cima": "\U0001F44D",
    "polegar pra cima": "\U0001F44D",
    "cora\u00e7\u00e3o": "\u2764\uFE0F",
    "coracao": "\u2764\uFE0F",
    "sorrindo": "\U0001F600",
    "sorriso": "\U0001F600",
    "gargalhada": "\U0001F602",
    "chorando": "\U0001F622",
    "triste": "\U0001F622",
    "pensativo": "\U0001F914",
    "pensando": "\U0001F914",
    "joinha": "\U0001F44D",
    "palmas": "\U0001F44F",
    "foguete": "\U0001F680",
    "fogo": "\U0001F525",
    "olhos": "\U0001F440",
    "festa": "\U0001F389",
    "confete": "\U0001F389",
    "rezando": "\U0001F64F",
    "beijo": "\U0001F618",
}
_EMOJI_RE = re.compile(
    r"(?<![\w'\u2019])emoji\s+(" + "|".join(re.escape(k) for k in EMOJI_PHRASES) + r")(?![\w'\u2019])",
    re.IGNORECASE | re.UNICODE,
)


def _replace_emoji_phrases(text: str) -> str:
    """Replace recognized 'emoji <name>' phrases with their characters."""
    if "emoji" not in text.lower():
        return text

    def repl(m: re.Match[str]) -> str:
        key = " ".join(_WORD_RE.findall(m.group(1))).lower()
        return EMOJI_PHRASES.get(key, m.group(0))

    return _EMOJI_RE.sub(repl, text)


# Characters considered sentence terminators.
_TERMINATORS = ".?!…"
# Closing characters that may legitimately follow a terminator: `."` or `?)`.
_CLOSERS = "\"'”’)]»"
# Word characters including accented Latin letters (str \w already covers them
# in Python 3, but we also want to treat apostrophes inside words as part of
# the word: "don't", "d'água").
_WORD_RE = re.compile(r"[\w'’]+", re.UNICODE)


def _norm_token(tok: str) -> str:
    """Normalise a whitespace token for comparisons: lowercase, no punctuation."""
    return "".join(_WORD_RE.findall(tok)).lower()


class TextCleaner:
    """Deterministic, stdlib-only cleanup of raw Whisper text.

    Args:
        fillers: words always removed when standalone. Defaults to
            :data:`DEFAULT_FILLERS`.
        ambiguous_fillers: words removed only in clear hesitation contexts
            (see :data:`DEFAULT_AMBIGUOUS_FILLERS`).
        language: optional ISO code of the transcript. ``"en"`` makes the
            ambiguous fillers behave like ordinary fillers. May be updated at
            any time (e.g. once the transcriber locks the language).
        min_overlap_words: shortest word overlap with ``previous`` that is
            stripped. 1-word overlaps are too often coincidental ("...said no."
            / "No one knew"), so the default is 2.
        max_overlap_words: longest overlap searched (bounded for speed).

    The instance holds no per-call state, so a single cleaner can be shared,
    but it is intended to be used from the inference thread only.
    """

    def __init__(
        self,
        fillers: Iterable[str] | None = None,
        ambiguous_fillers: Iterable[str] | None = None,
        language: str | None = None,
        min_overlap_words: int = 2,
        max_overlap_words: int = 12,
    ) -> None:
        self.fillers: tuple[str, ...] = tuple(DEFAULT_FILLERS if fillers is None else fillers)
        self.ambiguous_fillers: tuple[str, ...] = tuple(
            DEFAULT_AMBIGUOUS_FILLERS if ambiguous_fillers is None else ambiguous_fillers
        )
        self.language = language
        self.min_overlap_words = max(1, int(min_overlap_words))
        self.max_overlap_words = max(self.min_overlap_words, int(max_overlap_words))
        self._filler_re = self._compile_fillers(self.fillers, strict=False)
        self._ambiguous_re = self._compile_fillers(self.ambiguous_fillers, strict=True)
        self._ambiguous_loose_re = self._compile_fillers(self.ambiguous_fillers, strict=False)
        #: master switch ("Remover palavras de preenchimento")
        self.remove_fillers = True
        self._lang_strict = {k: self._compile_fillers(v, strict=True) for k, v in LANGUAGE_FILLERS.items()}
        self._lang_sounds = {k: self._compile_fillers(v, strict=False) for k, v in LANGUAGE_SOUNDS.items()}

    # ------------------------------------------------------------------ public API
    def clean(self, text: str, previous: str = "", is_final: bool = True) -> str:
        """Return a cleaned copy of ``text``.

        Args:
            text: raw transcript text.
            previous: the text committed just before this one (usually the last
                cleaned final). Used to strip duplicated overlap and to decide
                whether the first word starts a new sentence.
            is_final: add terminal punctuation only for finals; partials are a
                moving target and must not grow a trailing period.
        """
        if not text:
            return ""
        try:
            out = self._collapse_whitespace(text)
            out = _replace_emoji_phrases(out)
            if self.remove_fillers:
                out = self._remove_fillers(out)
            out = self._collapse_repeats(out)
            if previous:
                out = self._strip_overlap(out, previous)
            out = self._fix_punctuation_spacing(out)
            if not out:
                return ""
            out = self._capitalize(out, previous)
            out = self._fix_pronoun_i(out)
            if is_final:
                out = self._ensure_terminal(out)
            return out
        except Exception:  # never let a cleanup bug drop the user's words
            logger.exception("TextCleaner failed; returning whitespace-normalised text")
            return self._collapse_whitespace(text)

    # ------------------------------------------------------------------ steps
    @staticmethod
    def _collapse_whitespace(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _compile_fillers(words: Iterable[str], strict: bool) -> re.Pattern[str] | None:
        """Build one alternation regex for a filler list.

        Each filler may be elongated by repeating its last letter ("hmmm",
        "uhhh"). An optional comma before and after is captured so the caller
        can decide how many commas survive. With ``strict=True`` the filler
        must be followed by a comma, an ellipsis, or the end of the text.
        """
        alts: list[str] = []
        for w in sorted({w.strip().lower() for w in words if w and w.strip()}, key=len, reverse=True):
            if w.endswith("...") or w.endswith("…"):
                core = w.rstrip(".…")
                alts.append(re.escape(core) + r"+(?:\.{2,}|…)")
            else:
                alts.append(re.escape(w) + re.escape(w[-1]) + "*" + r"(?:\.{2,}|…)?")
        if not alts:
            return None
        body = "|".join(alts)
        tail = r"(?=\s*(?:,|\.{2,}|…|$))" if strict else ""
        # (?<![\w'’]) / (?![\w'’]) act as Unicode-aware word boundaries.
        pattern = rf"(?P<pre>,\s*)?(?<![\w'’])(?:{body})(?![\w'’]){tail}(?P<post>\s*,)?"
        return re.compile(pattern, re.IGNORECASE | re.UNICODE)

    def _remove_fillers(self, text: str) -> str:
        def repl(m: re.Match[str]) -> str:
            # "well, um, okay" -> "well, okay": keep one comma only when the
            # filler was enclosed by commas on both sides.
            return ", " if (m.group("pre") and m.group("post")) else " "

        def repl_strict(m: re.Match[str]) -> str:
            # An ambiguous word counts as a hesitation only when it is isolated
            # by punctuation on the left too (or opens the text): "Um, so..." or
            # "I think, um, we". In "eu tenho um, ahn, carro" it is the article.
            before = m.string[:m.start()].rstrip()
            if m.group("pre") or not before or before[-1] in ",.;:!?…":
                return repl(m)
            return m.group(0)

        patterns: list[tuple[re.Pattern[str] | None, object]] = [(self._filler_re, repl)]
        lang = (self.language or "").lower()[:2]
        if lang in self._lang_sounds:
            patterns.append((self._lang_sounds[lang], repl))
        if lang in self._lang_strict:
            patterns.append((self._lang_strict[lang], repl_strict))
        if lang == "en":
            patterns.append((self._ambiguous_loose_re, repl))
        else:
            patterns.append((self._ambiguous_re, repl_strict))
            # Elongated forms ("ummm", "ahhh") are unambiguous in any language.
            patterns.append((self._elongated_ambiguous_re(), repl))
        for pat, fn in patterns:
            if pat is not None:
                text = pat.sub(fn, text)  # type: ignore[arg-type]
        text = self._collapse_whitespace(text)
        # Removal can leave a dangling comma at the start or before punctuation.
        text = re.sub(r"^[,;:\s]+", "", text)
        return text

    def _elongated_ambiguous_re(self) -> re.Pattern[str] | None:
        cached = getattr(self, "_elongated_cache", None)
        if cached is not None or not self.ambiguous_fillers:
            return cached
        alts = [re.escape(w) + re.escape(w[-1]) + "+" for w in self.ambiguous_fillers if w]
        pat = re.compile(
            rf"(?P<pre>,\s*)?(?<![\w'’])(?:{'|'.join(alts)})(?![\w'’])(?P<post>\s*,)?",
            re.IGNORECASE | re.UNICODE,
        )
        self._elongated_cache = pat
        return pat

    @staticmethod
    def _collapse_repeats(text: str) -> str:
        """Collapse back-to-back repeated n-grams (see module docstring).

        Longer n-grams are processed first so "I think I think" is handled as
        one bigram repeat instead of being left untouched by the unigram pass.
        The first copy is kept (it carries the original capitalisation); if the
        last copy ended in punctuation, that punctuation is moved onto the kept
        copy so sentence boundaries survive ("eu eu eu." -> "eu.").
        """
        tokens = text.split(" ")
        for n in (4, 3, 2, 1):
            min_run = 3 if n == 1 else 2
            if len(tokens) < n * min_run:
                continue
            norms = [_norm_token(t) for t in tokens]
            out: list[str] = []
            i = 0
            while i < len(tokens):
                gram = norms[i:i + n]
                if len(gram) < n or not all(gram):
                    out.append(tokens[i])
                    i += 1
                    continue
                run = 1
                while norms[i + run * n:i + (run + 1) * n] == gram:
                    run += 1
                if run >= min_run:
                    kept = tokens[i:i + n]
                    last_tok = tokens[i + run * n - 1]
                    trail = re.search(r"[^\w'’]+$", last_tok)
                    if trail and not re.search(r"[^\w'’]+$", kept[-1]):
                        kept = kept[:-1] + [kept[-1] + trail.group(0)]
                    out.extend(kept)
                    i += run * n
                else:
                    out.append(tokens[i])
                    i += 1
            tokens = out
        return " ".join(tokens)

    def _strip_overlap(self, text: str, previous: str) -> str:
        """Remove the longest prefix of ``text`` that repeats the end of ``previous``.

        Forced cuts carry ``overlap_s`` of audio into the next window, so the
        next transcript often starts with the last words of the previous one.
        """
        cur = text.split(" ")
        prev = self._collapse_whitespace(previous).split(" ")
        cur_n = [_norm_token(t) for t in cur]
        prev_n = [_norm_token(t) for t in prev]
        limit = min(len(cur_n), len(prev_n), self.max_overlap_words)
        for k in range(limit, self.min_overlap_words - 1, -1):
            if cur_n[:k] == prev_n[-k:] and all(cur_n[:k]):
                rest = " ".join(cur[k:])
                return re.sub(r"^[\s,;:.]+", "", rest)
        return text

    @staticmethod
    def _fix_punctuation_spacing(text: str) -> str:
        t = text
        # No space before closing punctuation: "word ," -> "word,".
        t = re.sub(r"\s+([,.;:!?%…)\]}»])", r"\1", t)
        # No space after opening brackets.
        t = re.sub(r"([(\[{«])\s+", r"\1", t)
        # Squash duplicated commas/semicolons and comma-before-terminator.
        t = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", t)
        t = re.sub(r"[,;:]+(?=[.?!…])", "", t)
        # Collapse "!!" / "??" but keep a 3-dot ellipsis and "?!".
        t = re.sub(r"([!?])\1+", r"\1", t)
        t = re.sub(r"\.{4,}", "...", t)
        t = re.sub(r"(?<!\.)\.\.(?!\.)", ".", t)
        # Space after , ; : ! ? when directly followed by a letter (not digits:
        # "3,5" and "10:30" must stay intact).
        t = re.sub(r"([,;:!?])(?=[^\W\d_])", r"\1 ", t)
        # Space after a period between two words ("fim.Depois" -> "fim. Depois")
        # but not inside abbreviations/domains ("e.g.", "site.com").
        t = re.sub(r"(?<=[^\W\d_]{2})\.(?=[^\W\d_]*[A-ZÀ-ÖØ-Þ])", ". ", t)
        t = re.sub(r"\s{2,}", " ", t).strip()
        # Leading punctuation is meaningless.
        t = re.sub(r"^[,;:.!?\s]+(?!\.)", "", t) if not t.startswith("...") else t
        return t.strip()

    @staticmethod
    def _upper_first_letter(s: str) -> str:
        for idx, ch in enumerate(s):
            if ch.isalpha():
                return s[:idx] + ch.upper() + s[idx + 1:]
            if ch.isdigit():
                return s
        return s

    def _capitalize(self, text: str, previous: str) -> str:
        prev = previous.rstrip().rstrip(_CLOSERS)
        starts_sentence = not prev or prev[-1] in _TERMINATORS
        if starts_sentence:
            text = self._upper_first_letter(text)
        # Capitalise after . ? ! (and an optional closing quote) followed by space.
        # "..." mid-sentence is often a pause, not a full stop: leave it alone.
        return re.sub(
            r"((?<!\.)[.?!][\"'”’)\]»]?\s+)([^\W\d_])",
            lambda m: m.group(1) + m.group(2).upper(),
            text,
        )

    @staticmethod
    def _fix_pronoun_i(text: str) -> str:
        # Standalone "i" and its contractions (i'm, i'll, i've, i'd). Portuguese
        # has no standalone "i", so this is safe for both languages.
        return re.sub(r"(?<![\w'’])i(?=(?:['’](?:m|ll|ve|d))?(?![\w'’]))", "I", text)

    @staticmethod
    def _ensure_terminal(text: str) -> str:
        core = text.rstrip(_CLOSERS)
        closers = text[len(core):]
        if not core:
            return text
        if core[-1] in _TERMINATORS:
            return text
        core = core.rstrip(",;: -–—")
        if not core:
            return text
        return core + "." + closers


# --------------------------------------------------------------------------- self-test
if __name__ == "__main__":
    c = TextCleaner()

    def check(got: str, want: str) -> None:
        assert got == want, f"\n  got:  {got!r}\n  want: {want!r}"

    # whitespace + terminal punctuation
    check(c.clean("  hello   world  "), "Hello world.")
    check(c.clean("hello world", is_final=False), "Hello world")
    check(c.clean(""), "")
    check(c.clean("   "), "")

    # fillers (en)
    check(c.clean("uh I think, um, we should go"), "I think, we should go.")
    # without a language hint a mid-sentence "um" may be the pt article: kept
    check(c.clean("uh I think um, we should go"), "I think um, we should go.")
    check(TextCleaner(language="en").clean("uh I think um, we should go"),
          "I think we should go.")
    check(c.clean("well, uh, okay"), "Well, okay.")
    check(c.clean("hmmm that is right"), "That is right.")
    check(c.clean("Um, so the plan is ready"), "So the plan is ready.")
    # fillers (pt) — "é" alone is a verb and "um" is an article: keep them
    check(c.clean("é... eu acho que ãh vai dar certo"), "Eu acho que vai dar certo.")
    check(c.clean("isso é muito bom"), "Isso é muito bom.")
    check(c.clean("eu tenho um carro"), "Eu tenho um carro.")
    check(c.clean("eu tenho um, ahn, carro"), "Eu tenho um, carro.")
    check(c.clean("eu acho, um, que sim"), "Eu acho, que sim.")
    check(c.clean("é isso um"), "É isso um.")  # article/number at the end is kept
    check(c.clean("ummm eu acho"), "Eu acho.")
    # language hint makes "um" an ordinary filler
    check(TextCleaner(language="en").clean("I um think so"), "I think so.")
    # only-filler input disappears
    check(c.clean("uh, hmm."), "")
    # custom filler list
    check(TextCleaner(fillers=["tipo"]).clean("tipo eu fui lá"), "Eu fui lá.")

    # repeated n-grams
    check(c.clean("eu eu eu vou embora"), "Eu vou embora.")
    check(c.clean("I think I think it works"), "I think it works.")
    check(c.clean("very very good"), "Very very good.")          # legit double kept
    check(c.clean("muito muito bom"), "Muito muito bom.")        # legit double kept
    check(c.clean("very very very good"), "Very good.")
    check(c.clean("a gente a gente vai"), "A gente vai.")
    check(c.clean("thank you thank you thank you"), "Thank you.")
    check(c.clean("ok ok ok."), "Ok.")
    check(c.clean("I, I, I don't know"), "I, don't know.")
    check(c.clean("eu vou eu vou eu vou lá"), "Eu vou lá.")

    # overlap with previous
    check(c.clean("going to the store tomorrow", previous="I am going to the store"),
          "tomorrow.")  # continuation: previous had no terminator
    check(c.clean("da semana que vem", previous="Vamos marcar para o fim da semana"),
          "que vem.")
    check(c.clean("I am going to the store", previous="I am going to the store"), "")
    # 1-word overlaps are ignored (too often coincidental)
    check(c.clean("no one knew", previous="She said no."), "No one knew.")
    # continuation of an unfinished sentence keeps its case
    check(c.clean("and then we left", previous="We ate dinner"), "and then we left.")

    # punctuation spacing
    check(c.clean("hello , world ."), "Hello, world.")
    check(c.clean("wait,what?really"), "Wait, what? Really.")
    check(c.clean("o valor é 3,5 às 10:30"), "O valor é 3,5 às 10:30.")
    check(c.clean("oi!! tudo bem??"), "Oi! Tudo bem?")
    check(c.clean("fim.Depois começa"), "Fim. Depois começa.")
    check(c.clean("visit site.com now"), "Visit site.com now.")
    check(c.clean("ele disse ( baixinho ) que sim"), "Ele disse (baixinho) que sim.")
    check(c.clean("hmm,, ok ,."), "Ok.")

    # capitalisation
    check(c.clean("primeira frase. segunda frase? terceira!"),
          "Primeira frase. Segunda frase? Terceira!")
    check(c.clean("ótimo. é isso"), "Ótimo. É isso.")
    check(c.clean("hmm... e então"), "E então.")
    check(c.clean("bem... e então"), "Bem... e então.")

    # pronoun i
    check(c.clean("i think i'm ready and i'll go"), "I think I'm ready and I'll go.")
    check(c.clean("wi-fi is fine"), "Wi-fi is fine.")

    # terminal punctuation
    check(c.clean("is it done?"), "Is it done?")
    check(c.clean("ele disse \"sim\""), "Ele disse \"sim.\"")  # period goes inside the closing quote
    check(c.clean("ele perguntou \"sério?\""), "Ele perguntou \"sério?\"")
    check(c.clean("and so,"), "And so.")
    check(c.clean("to be continued..."), "To be continued...")

    print("postprocess self-test: all checks passed")
