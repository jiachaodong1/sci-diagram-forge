"""Conservative candidate extraction: build a draft plan from source spans.

The extractor only proposes items whose wording is explicit in the material.
Everything it emits carries the span id and exact quote.  Ambiguous items are
parked under ``candidates`` for the agent to accept or reject; the build step
never draws an item that has no verifiable source anchor.
"""
from __future__ import annotations

import re
from pathlib import Path

from sd_util import (ensure_dir, first_value, json_load, json_dump, norm_key,
                     norm_text, parse_number, utcnow, write_text)

# --------------------------------------------------------------------------
# Vocabulary of relation types (kept in assets/vocab.json too)
# --------------------------------------------------------------------------
REL_SYNONYMS = {
    "activate": "activates", "activates": "activates", "activated": "activates",
    "promote": "activates", "promotes": "activates", "promoted": "activates",
    "induce": "activates", "induces": "activates", "induced": "activates",
    "upregulate": "activates", "upregulates": "activates", "upregulated": "activates",
    "stimulate": "activates", "stimulates": "activates", "stimulated": "activates",
    "enhance": "activates", "enhances": "activates", "enhanced": "activates",
    "increase": "activates", "increases": "activates", "increased": "activates",
    "inhibit": "inhibits", "inhibits": "inhibits", "inhibited": "inhibits",
    "repress": "inhibits", "represses": "inhibits", "repressed": "inhibits",
    "suppress": "inhibits", "suppresses": "inhibits", "suppressed": "inhibits",
    "downregulate": "inhibits", "downregulates": "inhibits", "downregulated": "inhibits",
    "block": "inhibits", "blocks": "inhibits", "blocked": "inhibits",
    "reduce": "inhibits", "reduces": "inhibits", "reduced": "inhibits",
    "decrease": "inhibits", "decreases": "inhibits", "decreased": "inhibits",
    "attenuate": "inhibits", "attenuates": "inhibits", "attenuated": "inhibits",
    "bind": "binds", "binds": "binds", "binding": "binds",
    "interact": "binds", "interacts": "binds", "interacting": "binds",
    "associate": "binds", "associates": "binds",
    "phosphorylate": "modifies", "phosphorylates": "modifies", "phosphorylated": "modifies",
    "ubiquitinate": "modifies", "ubiquitinates": "modifies",
    "acetylate": "modifies", "acetylates": "modifies",
    "methylate": "modifies", "methylates": "modifies",
    "cleave": "modifies", "cleaves": "modifies", "cleaved": "modifies",
    "transport": "transports", "transports": "transports", "transported": "transports",
    "translocate": "transports", "translocates": "transports", "translocated": "transports",
    "export": "transports", "exports": "transports", "import": "transports", "imports": "transports",
    "convert": "converts", "converts": "converts", "converted": "converts",
    "metabolize": "converts", "metabolizes": "converts", "metabolized": "converts",
    "upstream": "upstream_of", "downstream": "downstream_of",
    "require": "required_for", "requires": "required_for", "required": "required_for",
    "contain": "contains", "contains": "contains", "comprise": "contains", "comprises": "contains",
    "include": "contains", "includes": "contains",
    "part": "part_of", "component": "part_of", "subunit": "part_of",
    "regulate": "regulates", "regulates": "regulates", "regulated": "regulates",
    "modulate": "regulates", "modulates": "regulates",
    "cause": "causes", "causes": "causes", "caused": "causes",
    "drive": "causes", "drives": "causes", "driven": "causes",
    "mediate": "causes", "mediates": "causes", "mediated": "causes",
    "促进": "activates", "激活": "activates", "上调": "activates", "增强": "activates",
    "诱导": "activates", "提高": "activates",
    "抑制": "inhibits", "下调": "inhibits", "阻遏": "inhibits", "减弱": "inhibits",
    "降低": "inhibits",
    "结合": "binds", "互作": "binds", "相互作用": "binds",
    "转运": "transports", "运输": "transports", "转移到": "transports",
    "转化为": "converts", "代谢为": "converts",
    "包含": "contains", "包括": "contains", "组成": "contains",
    "调控": "regulates", "调节": "regulates",
    "导致": "causes", "引起": "causes", "引发": "causes", "依赖": "required_for",
}

STOPWORD_START = {"the", "a", "an", "this", "these", "those", "we", "our", "it", "its",
                  "they", "their", "such", "both", "all", "each", "here", "there",
                  "however", "therefore", "thus", "moreover", "furthermore", "in", "on",
                  "at", "by", "for", "with", "from", "as", "that", "which", "who",
                  "these", "those", "not", "no", "figure", "fig", "table", "data",
                  "results", "study", "article", "supplementary"}
BAD_ENTITY_SUBSTR = {"figure", "fig.", "table", "supplementary", "https", "doi", "et al",
                     "we ", "our ", "this study", "these data", "the data"}

PHRASE = r"[A-Za-z0-9Α-Ωα-ωµμ°+\-‐/\. ]{2,70}"
PHRASE_SUBJ = r"[A-Za-z0-9Α-Ωα-ωµμ°+\-‐/\. ]{2,70}?"
PHRASE_CJK = r"[^。！？；，,]{2,40}"


def clean_phrase(p: str) -> str | None:
    p = norm_text(p)
    p = re.sub(r"^[\s\(\[\{,;:–-]+", "", p)
    p = re.sub(r"[\s,;:\(\[\{–-]+$", "", p)
    p = re.sub(r"^(?:and|but|while|whereas|where|when|which|that|although|because|if)\s+", "", p, flags=re.I)
    p = re.sub(r"^(?:the|a|an|this|these|those|our|its|their|his|her)\s+", "", p, flags=re.I)
    p = p.strip(" .")
    if not p or len(p) < 2 or len(p) > 64:
        return None
    if p.lower() in STOPWORD_START or p.lower() in {"it", "they", "we"}:
        return None
    if p.lower().startswith(tuple(BAD_ENTITY_SUBSTR)):
        return None
    if not re.search(r"[A-Za-z一-鿿Α-Ωα-ω]", p):
        return None
    if len(p.split()) > 8:
        return None
    if re.fullmatch(r"[\d\s\.\-+/%°]+", p):
        return None
    if re.search(r"\b(?:is|are|was|were|has|have|had|can|may|might|could|will|would|should)\b", p, re.I):
        # phrases containing a finite verb are clauses, not entities
        return None
    if p.lower() in {"in vitro", "in vivo", "ex vivo", "et al"}:
        return None
    # Truncate a greedy phrase at the next clause boundary or relation verb so
    # that "TGF-beta activates SMAD3 and increases X" yields TGF-beta/SMAD3/X.
    p = re.split(r"\s+(?:and|but|while|whereas)\s+(?=[A-Za-z0-9Α-Ωα-ωµμ])", p,
                 maxsplit=1, flags=re.I)[0]
    p = re.split(r"\s+(?:activates?|inhibits?|promotes?|induces?|upregulates?|"
                 r"downregulates?|suppresses?|represses?|stimulates?|enhances?|"
                 r"binds?|interacts?|targets?|requires?|contains?|includes?|"
                 r"increases?|decreases?|reduces?|blocks?)\b", p,
                 maxsplit=1, flags=re.I)[0]
    # Trim clause tails and adverbs that a greedy phrase may have captured.
    p = re.split(r"\s+(?:which|that|while|whereas|when|after|before|during|thereby|"
                 r"and\s+then)\s+", p, maxsplit=1, flags=re.I)[0]
    prev = None
    while p != prev:
        prev = p
        p = re.sub(r"\s+(?:and|or|but|with|by|from|to|in|on|at|of|for|directly|"
                   r"strongly|significantly|also|then|that|which)\s*$", "", p, flags=re.I).strip()
    p = norm_text(p).strip(" .")
    if not p or len(p) < 2:
        return None
    return p


ENTITY_TYPE_RULES = [
    ("process", re.compile(r"\b(?:transcription|expression|activation|inhibition|signaling|"
                           r"phosphorylation|degradation|secretion|production|survival|"
                           r"proliferation|apoptosis|autophagy|migration|translation|"
                           r"localization|accumulation|metabolism|synthesis|transport|"
                           r"growth|cycle|invasion|differentiation|formation)$", re.I)),
    ("cell", re.compile(r"\b(?:cells?|cytes?|blasts?|macrophages?|neutrophils?|lymphocytes?|"
                        r"fibroblasts?|astrocytes?|microglia|neurons?|organoids?)\b", re.I)),
    ("compartment", re.compile(r"\b(?:nucleus|nuclear|cytoplasm|cytosol|membrane|mitochondri\w*|"
                               r"lysosom\w*|golgi|extracellular|secreted|vesicles?|"
                               r"endosom\w*|peroxisom\w*)\b", re.I)),
    ("gene", re.compile(r"\b(?:[A-Z]{2,}[A-Z0-9]*\d+[A-Z0-9]*|[A-Z]{2,}[0-9]+|"
                        r"[A-Z]{2,}[A-Z0-9]*-[A-Z0-9]+)\b")),
    ("protein", re.compile(r"\b(?:[A-Z][a-z]+[0-9]+|[A-Z]{2,}|[A-Za-z]+(?:ase|in|R)\b|"
                           r"p[0-9]{2,3}|[A-Z]{1,4}-[A-Za-z0-9]+)\b")),
]


def guess_type(label: str) -> str:
    for name, rx in ENTITY_TYPE_RULES:
        if rx.search(label):
            return name
    if re.search(r"(?:ib|mab|mycin|cillin|statin|azole|platin)\b", label, re.I):
        return "drug"
    return "entity"


class CandidateBook:
    def __init__(self):
        self.entities: dict[str, dict] = {}
        self.relations: list[dict] = []
        self.relation_keys = set()

    def add_entity(self, label: str, span: dict, extra_type=None):
        label = clean_phrase(label)
        if not label:
            return None
        key = norm_key(label)
        if not key or len(key) < 2:
            return None
        if key not in self.entities:
            self.entities[key] = {
                "id": None, "label": label, "type": extra_type or guess_type(label),
                "aliases": [], "mentions": [],
                "source_refs": [{"span": span["id"], "quote": span["text"][:500]}],
                "_score": 0,
            }
        e = self.entities[key]
        e["_score"] += 1
        if span["id"] not in [m["span"] for m in e["mentions"]]:
            e["mentions"].append({"span": span["id"], "quote": span["text"][:500],
                                  "locator": span.get("locator")})
        if label != e["label"] and norm_key(label) == key and label not in e["aliases"]:
            # prefer the richer surface form
            if (any(c.isupper() for c in label) and not any(c.isupper() for c in e["label"])) or \
                    len(label) > len(e["label"]) and any(c.isdigit() for c in label):
                e["aliases"].append(e["label"])
                e["label"] = label
            else:
                e["aliases"].append(label)
        return key

    def add_relation(self, a: str, b: str, rtype: str, span: dict, quote: str, via: str):
        ka, kb = norm_key(a), norm_key(b)
        if not ka or not kb or ka == kb:
            return
        key = (ka, kb, rtype)
        if key in self.relation_keys:
            return
        self.relation_keys.add(key)
        self.relations.append({
            "id": None, "from_label": a, "to_label": b, "type": rtype, "via": via,
            "source_refs": [{"span": span["id"], "quote": quote[:600]}],
        })


# --------------------------------------------------------------------------
# English / Chinese pattern extraction
# --------------------------------------------------------------------------
EN_ACT = r"activates?|activated|promotes?|promoted|induces?|induced|upregulates?|upregulated|stimulates?|stimulated|enhances?|enhanced|increases?|increased"
EN_INH = r"inhibits?|inhibited|represses?|repressed|suppresses?|suppressed|downregulates?|downregulated|blocks?|blocked|reduces?|reduced|decreases?|decreased|attenuates?|attenuated"
EN_BIND = r"binds?|binding|interacts?\s+with|interacting\s+with|associates?\s+with"
EN_MOD = r"phosphorylates?|phosphorylated|ubiquitinates?|acetylates?|methylates?|cleaves?|cleaved"
EN_TRANS = r"transports?|transported|translocates?|translocated|exports?|imports?"
EN_CONV = r"converts?|converted|metabolizes?|metabolized"

PATTERNS = [
    # active: A activates B
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?:directly\s+|strongly\s+)?(?P<v>{EN_ACT})\s+(?:the\s+)?(?P<b>{PHRASE})", re.I), "active", "activates"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?:directly\s+|strongly\s+)?(?P<v>{EN_INH})\s+(?:the\s+)?(?P<b>{PHRASE})", re.I), "active", "inhibits"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?P<v>{EN_BIND})\s+(?P<b>{PHRASE})", re.I), "active", "binds"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?P<v>{EN_MOD})\s+(?P<b>{PHRASE})", re.I), "active", "modifies"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?P<v>{EN_TRANS})\s+(?:to|into|across)\s+(?:the\s+)?(?P<b>{PHRASE})", re.I), "active", "transports"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?P<v>{EN_CONV})\s+(?:in)?to\s+(?P<b>{PHRASE})", re.I), "active", "converts"),
    # passive: B is activated by A
    (re.compile(rf"(?P<b>{PHRASE})\s+(?:is|are|was|were)\s+(?:directly\s+|strongly\s+)?(?P<v>{EN_ACT})\s+by\s+(?P<a>{PHRASE})", re.I), "passive_act", "activates"),
    (re.compile(rf"(?P<b>{PHRASE})\s+(?:is|are|was|were)\s+(?:directly\s+)?(?P<v>{EN_INH})\s+by\s+(?P<a>{PHRASE})", re.I), "passive_inh", "inhibits"),
    # spatial / hierarchy
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?:acts?|functions?|signals?)\s+upstream\s+of\s+(?P<b>{PHRASE})", re.I), "active", "upstream_of"),
    (re.compile(rf"(?P<b>{PHRASE})\s+(?:acts?|functions?|signals?|lies?)\s+downstream\s+of\s+(?P<a>{PHRASE})", re.I), "passive_act", "upstream_of"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?:is|are)\s+(?:required|necessary|essential)\s+for\s+(?P<b>{PHRASE})", re.I), "active", "required_for"),
    (re.compile(rf"(?P<b>{PHRASE})\s+(?:requires?|depends?\s+on)\s+(?P<a>{PHRASE})", re.I), "active", "required_for"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?:contains?|includes?|comprises?)\s+(?P<b>{PHRASE})", re.I), "active", "contains"),
    (re.compile(rf"(?P<b>{PHRASE})\s+(?:is|are)\s+(?:a\s+|an\s+)?(?:component|subunit|part|member)\s+of\s+(?P<a>{PHRASE})", re.I), "passive_act", "part_of"),
    # targeting / expression / association / localization
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?:directly\s+)?targets?\s+(?P<b>{PHRASE})", re.I), "active", "regulates"),
    (re.compile(rf"(?P<b>{PHRASE})\s+(?:is|are)\s+(?:a\s+)?(?:direct\s+)?(?:downstream\s+)?target\s+of\s+(?P<a>{PHRASE})", re.I), "passive_act", "regulates"),
    (re.compile(rf"(?P<b>{PHRASE})\s+(?:expression|transcription|levels?|activity|phosphorylation)\s+(?:is|are|was|were)\s+(?:significantly\s+|strongly\s+)?(?:increased|enhanced|induced|upregulated|elevated)\s+by\s+(?P<a>{PHRASE})", re.I), "passive_act", "activates"),
    (re.compile(rf"(?P<b>{PHRASE})\s+(?:expression|transcription|levels?|activity|phosphorylation)\s+(?:is|are|was|were)\s+(?:significantly\s+|strongly\s+)?(?:decreased|reduced|inhibited|suppressed|downregulated|lowered)\s+by\s+(?P<a>{PHRASE})", re.I), "passive_inh", "inhibits"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?:is|are)\s+(?:directly\s+)?(?:associated|correlated)\s+with\s+(?P<b>{PHRASE})", re.I), "assoc", "association"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+and\s+(?P<b>{PHRASE})\s+(?:directly\s+)?interact", re.I), "active", "binds"),
    (re.compile(rf"(?P<a>{PHRASE_SUBJ})\s+(?:localizes?|is\s+localized)\s+(?:to|in)\s+(?:the\s+)?(?P<b>{PHRASE})", re.I), "active", "transports"),
    # arrows / inhibition glyphs
    (re.compile(r"(?P<a>[A-Za-z0-9Α-Ωα-ωµμ][A-Za-z0-9Α-Ωα-ωµμ°+\-/\. ]{1,40}?)\s*(?:→|⟶|-->|->)\s*(?P<b>[A-Za-z0-9Α-Ωα-ωµμ][A-Za-z0-9Α-Ωα-ωµμ°+\-/\. ]{1,40})"), "arrow", "activates"),
    (re.compile(r"(?P<a>[A-Za-z0-9Α-Ωα-ωµμ][A-Za-z0-9Α-Ωα-ωµμ°+\-/\. ]{1,40}?)\s*(?:—\||-\||⊣|⟞)\s*(?P<b>[A-Za-z0-9Α-Ωα-ωµμ][A-Za-z0-9Α-Ωα-ωµμ°+\-/\. ]{1,40})"), "inhibit_glyph", "inhibits"),
]

ZH_PATTERNS = [
    (re.compile(rf"(?P<a>{PHRASE_CJK})(?:显著|明显|直接)?(?:促进|激活|上调|增强|诱导|提高)(?:了)?(?P<b>{PHRASE_CJK})"), "zh", "activates"),
    (re.compile(rf"(?P<a>{PHRASE_CJK})(?:显著|明显|直接)?(?:抑制|下调|阻遏|减弱|降低)(?:了)?(?P<b>{PHRASE_CJK})"), "zh", "inhibits"),
    (re.compile(rf"(?P<a>{PHRASE_CJK})(?:相互)?(?:结合|互作|相互作用)(?:于)?(?P<b>{PHRASE_CJK})"), "zh", "binds"),
    (re.compile(rf"(?P<a>{PHRASE_CJK})(?:转运|运输|转移)(?:到|至)(?P<b>{PHRASE_CJK})"), "zh", "transports"),
    (re.compile(rf"(?P<a>{PHRASE_CJK})(?:转化|代谢)(?:为|成)(?P<b>{PHRASE_CJK})"), "zh", "converts"),
    (re.compile(rf"(?P<b>{PHRASE_CJK})是(?P<a>{PHRASE_CJK})的(?:一部分|组分|亚基|成员)"), "zh", "part_of"),
    (re.compile(rf"(?P<a>{PHRASE_CJK})(?:包含|包括|由.{0,12}组成)(?P<b>{PHRASE_CJK})"), "zh", "contains"),
    (re.compile(rf"(?P<a>{PHRASE_CJK})(?:调控|调节)(?:了)?(?P<b>{PHRASE_CJK})"), "zh", "regulates"),
    (re.compile(rf"(?P<a>{PHRASE_CJK})(?:导致|引起|引发)(?:了)?(?P<b>{PHRASE_CJK})"), "zh", "causes"),
]

_REL_VERB_RE = re.compile(
    r"\b(?:activates?|inhibits?|promotes?|promoted|induces?|induced|upregulates?|"
    r"downregulates?|suppresses?|repressed|represses|stimulates?|enhances?|increases?|"
    r"decreases?|reduces?|blocks?|binds?|interacts?|targets?|requires?|contains?|"
    r"includes?|transports?|translocates?|converts?|metabolizes?|phosphorylates?|"
    r"localizes?)\b", re.I)


def clause_variants(text: str) -> list[str]:
    """Split 'S V1 O1 and V2 O2' into the original plus 'S V2 O2' variants."""
    out = [text]
    m = _REL_VERB_RE.search(text)
    if not m:
        return out
    subj = text[: m.start()].strip(" ,;:")
    tail = text[m.start():]
    chunks = re.split(
        r"[,;]?\s+and\s+(?=(?:also\s+|subsequently\s+|then\s+)?"
        r"(?:activates?|inhibits?|promotes?|induces?|upregulates?|downregulates?|"
        r"suppresses?|represses?|stimulates?|enhances?|increases?|decreases?|"
        r"reduces?|blocks?|binds?|interacts?|targets?|requires?|contains?|"
        r"includes?|transports?|translocates?|converts?|metabolizes?|phosphorylates?)\b)",
        tail, flags=re.I)
    if len(chunks) > 1:
        for ch in chunks[1:]:
            piece = (subj + " " + ch).strip()
            if piece and piece != text:
                out.append(norm_text(piece))
    return out


COMPARTMENT_EN = re.compile(
    r"\b(?:in|within|into|at|to)\s+the\s+(nucleus|nucleolus|cytoplasm|cytosol|mitochondria|"
    r"mitochondrial matrix|plasma membrane|cell membrane|endoplasmic reticulum|golgi|"
    r"lysosome|endosome|extracellular space|secretory vesicles?)\b", re.I)
COMPARTMENT_ZH = re.compile(r"在(细胞核|核内|细胞质|细胞膜|线粒体|内质网|高尔基体|溶酶体|细胞外)(?:中|内)?")

LOC_EN = re.compile(
    r"\b(?:localizes?|translocates?|is\s+localized|are\s+localized|accumulates?|"
    r"is\s+transported|are\s+transported)\s+(?:to|into|in)\s+(?:the\s+)?"
    r"(nucleus|nucleolus|cytoplasm|cytosol|mitochondria|plasma membrane|"
    r"cell membrane|endoplasmic reticulum|golgi|lysosome|endosome|"
    r"extracellular space)\b", re.I)


def _is_clause(p: str) -> bool:
    return bool(re.search(r"[.;!?]", p)) or len(p.split()) > 7


def extract_from_span(span: dict, book: CandidateBook):
    text = span["text"]
    matched_any = False
    NEG = re.compile(r"\b(?:not|no|cannot|can't|fail(?:s|ed)?\s+to|unable\s+to|does\s+not|"
                     r"did\s+not|without)\b", re.I)
    NEG_ZH = re.compile(r"(?:不|未|无法|未能|不能)(?:再)?(?:促进|激活|抑制|下调|上调|结合|转运|调控|诱导)")
    for tv in clause_variants(text):
        for rx, mode, rtype in PATTERNS:
            for m in rx.finditer(tv):
                if NEG.search(m.group(0)) or NEG_ZH.search(m.group(0)):
                    continue
                a = clean_phrase(m.group("a"))
                b = clean_phrase(m.group("b"))
                if not a or not b:
                    continue
                if _is_clause(a) or _is_clause(b):
                    continue
                # avoid a phrase that swallowed the other side
                if norm_key(a) in norm_key(b) or norm_key(b) in norm_key(a):
                    continue
                if rtype == "transports" and b.strip().lower() in {
                        "nucleus", "nucleolus", "cytoplasm", "cytosol", "mitochondria",
                        "plasma membrane", "cell membrane", "endoplasmic reticulum",
                        "golgi", "lysosome", "endosome", "extracellular space",
                        "secretory vesicles", "membrane"}:
                    # localization is represented by a compartment group instead
                    continue
                book.add_entity(a, span)
                book.add_entity(b, span)
                book.add_relation(a, b, rtype, span, text[:600], mode)
                matched_any = True
        for rx, mode, rtype in ZH_PATTERNS:
            for m in rx.finditer(tv):
                a = clean_phrase(m.group("a"))
                b = clean_phrase(m.group("b"))
                if not a or not b or _is_clause(a) or _is_clause(b):
                    continue
                book.add_entity(a, span)
                book.add_entity(b, span)
                book.add_relation(a, b, rtype, span, text[:600], mode)
                matched_any = True
    return matched_any


def extract_compartments(materials: dict, entities: list[dict]) -> dict:
    """Attach an entity to a stated compartment using the nearest preceding label.

    "IL-6 inhibits SMAD3 in the nucleus" localizes SMAD3, not IL-6; only the
    entity label immediately before the preposition is assigned.
    """
    members: dict[str, dict[str, dict]] = {}

    def best_entity(prefix: str):
        p = prefix.rstrip(" ,;:")
        best = None
        for e in entities:
            lab = e.get("label") or ""
            if len(lab) < 2:
                continue
            if p.lower().endswith(lab.lower()) or re.search(
                    r"(?<![A-Za-z0-9])" + re.escape(lab) + r"\s*$", p, re.I):
                if best is None or len(lab) > len(best.get("label") or ""):
                    best = e
        return best

    for span in materials.get("spans", []):
        t = span["text"]
        for m in COMPARTMENT_EN.finditer(t):
            comp = m.group(1).strip()
            e = best_entity(t[: m.start()])
            if e:
                members.setdefault(e["id"], {})[comp.title()] = {
                    "span": span["id"], "quote": t[:400], "label": comp.title()}
        for m in COMPARTMENT_ZH.finditer(t):
            comp = m.group(1).strip()
            e = best_entity(t[: m.start()])
            if e:
                members.setdefault(e["id"], {})[comp] = {
                    "span": span["id"], "quote": t[:400], "label": comp}
        for m in LOC_EN.finditer(t):
            comp = m.group(1).strip()
            e = best_entity(t[: m.start()])
            if e:
                members.setdefault(e["id"], {})[comp.title()] = {
                    "span": span["id"], "quote": t[:400], "label": comp.title()}
    return {"members": {k: v for k, v in members.items()}}


# --------------------------------------------------------------------------
# Chart bootstrap
# --------------------------------------------------------------------------
CHART_KEYWORDS = {
    "bar": ["bar chart", "bar plot", "柱状图", "柱形图", "条形图"],
    "line": ["line chart", "line plot", "time course", "over time", "曲线图", "折线图", "时间曲线"],
    "scatter": ["scatter", "correlation", "散点图", "相关性"],
    "heatmap": ["heatmap", "heat map", "热图"],
    "dot": ["dot plot", "strip plot", "散点", "点图"],
}


def detect_chart_type(case: dict, task_md: str) -> str | None:
    blob = " ".join([str(first_value(case, ["task_type", "figure_type", "chart_type"], "") or ""),
                     task_md[:4000]]).lower()
    for ctype, kws in CHART_KEYWORDS.items():
        if any(k.lower() in blob for k in kws):
            return ctype
    return None


def _is_error_col(name: str) -> bool:
    return bool(re.search(r"(?:^|[_\s])(?:sd|sem|se|err|error|ci|std|stdev|sdv)$", name, re.I)
                or re.search(r"(?:_sd|_sem|_se|_err|_ci|_std)$", name, re.I))


def plan_charts(materials: dict, chart_type_hint: str | None) -> list[dict]:
    """Turn each usable data table into a minimal, data-driven chart plan.

    Rules: never aggregate; never mix units on one axis; a constant numeric
    column is metadata, not a series; the x column may not also be a series.
    """
    charts = []
    letter = ord("b")
    for table in materials.get("tables", []):
        cols = table["columns"]
        rows = table["rows"]
        if len(rows) < 2:
            continue
        numeric_idx = [i for i, c in enumerate(cols) if c.get("numeric")]
        if not numeric_idx:
            continue

        def col_vals(ci):
            out = []
            for row in rows:
                v = parse_number(row[ci]) if ci < len(row) else None
                if v is not None:
                    out.append(v)
            return out

        varying = [i for i in numeric_idx
                   if len(col_vals(i)) >= max(2, int(0.8 * len(rows)))
                   and len(set(col_vals(i))) >= 2]
        if not varying:
            continue
        cat_idx = []
        for i, c in enumerate(cols):
            if c.get("numeric"):
                continue
            vals = {norm_text(r[i]) for r in rows if i < len(r) and norm_text(r[i])}
            if 2 <= len(vals) <= 60:
                cat_idx.append(i)
        x_cat_i = cat_idx[0] if cat_idx else None
        value_idx = [i for i in varying
                     if not _is_error_col(cols[i]["name"])
                     and not re.search(r"(^|_)(id|index|no|number|n)$", cols[i]["name"], re.I)]
        if not value_idx:
            value_idx = list(varying)
        time_like = re.compile(r"(time|day|hour|week|dose|concentration|temp|age)", re.I)
        x_num_i = None
        if x_cat_i is None and len(varying) >= 2:
            tl = [i for i in varying if time_like.search(cols[i]["name"])]
            x_num_i = (tl[0] if tl else varying[0])
        if x_cat_i is not None:
            # A time column next to a categorical grouping is not a bar series.
            non_time = [i for i in value_idx if not time_like.search(cols[i]["name"])]
            if non_time:
                value_idx = non_time
        if x_num_i is not None:
            value_idx = [i for i in value_idx if i != x_num_i]
        if not value_idx:
            continue

        def series_entry(ci):
            c = cols[ci]
            return {"column": c["name"], "label": c["label"],
                    "unit": c.get("unit"), "name": c["name"]}

        unit_groups: dict[str, list] = {}
        for ci in value_idx:
            unit_groups.setdefault(cols[ci].get("unit") or "", []).append(ci)
        for unit, group in unit_groups.items():
            ctype = chart_type_hint
            if ctype in ("line", "scatter") and x_num_i is None:
                ctype = "bar"
            if ctype is None:
                if x_num_i is not None and x_cat_i is None:
                    ctype = "line"
                elif x_cat_i is not None:
                    ctype = "bar"
                elif len(group) >= 2:
                    ctype = "scatter"
                else:
                    ctype = "bar"
            x_i = x_num_i if x_num_i is not None else (x_cat_i if x_cat_i is not None else 0)
            x_is_num = bool(cols[x_i].get("numeric"))
            if ctype == "scatter" and (x_num_i is None or len(group) < 2):
                ctype = "line" if x_num_i is not None else "bar"
            if ctype == "line" and x_num_i is None:
                ctype = "bar"
            color_by = "category" if (ctype == "bar" and len(group) == 1
                                      and x_cat_i is not None and not x_is_num) else "series"
            chart = {
                "id": f"C{len(charts)+1}", "panel": chr(letter + len(charts)),
                "type": ctype, "table": table["id"], "title": None,
                "x": cols[x_i]["name"], "series": [series_entry(ci) for ci in group],
                "x_label": cols[x_i]["label"], "x_unit": cols[x_i].get("unit"),
                "y_label": cols[group[0]]["label"], "y_unit": unit or None,
                "color_by": color_by,
                "data_source": {"table": table["id"], "span": table.get("span")},
            }
            charts.append(chart)
    return charts


# --------------------------------------------------------------------------
# Draft plan construction
# --------------------------------------------------------------------------
def expected_entities(case: dict) -> list[str]:
    out = []
    for key in ("expected_entities", "required_entities", "key_entities", "gold_entities"):
        v = first_value(case, [key], None)
        if isinstance(v, list):
            for item in v:
                if isinstance(item, str):
                    out.append(item)
                elif isinstance(item, dict):
                    for k in ("label", "name", "text", "id"):
                        if isinstance(item.get(k), str):
                            out.append(item[k])
                            break
    return out


def extract_flow_steps(materials: dict):
    """Parse numbered protocol/flowchart steps into process entities + flow edges."""
    STEP_RE = re.compile(r"(?:^|[.;]\s*)(?:step\s*|步骤\s*)(\d{1,2})\s*[\.:：\)]\s*", re.I)
    steps = []
    current = None
    feedback = []
    for span in materials.get("spans", []):
        if span.get("kind") == "table":
            continue
        t = norm_text(span["text"])
        matches = list(STEP_RE.finditer(t))
        if matches:
            for idx, m in enumerate(matches):
                a = m.end()
                b = matches[idx + 1].start() if idx + 1 < len(matches) else len(t)
                label = t[a:b].strip(" .;；")
                label = re.sub(r"^(?:the\s+)?", "", label, flags=re.I)
                if not label:
                    continue
                current = {"num": int(m.group(1)), "label": label[:140], "span": span,
                           "offset": a}
                steps.append(current)
            continue
        if current is not None and re.search(r"\b(if|when|unless)\b|如果|若", t, re.I):
            mb = re.search(r"(?:repeat|go\s+to|return\s+to|back\s+to|重复|返回|转(?:到|至))\s*"
                           r"(?:step\s*|步骤\s*)?(\d{1,2})", t, re.I)
            feedback.append({"from_num": current["num"],
                             "to_num": int(mb.group(1)) if mb else None,
                             "span": span, "label": t[:140]})
    # dedupe step numbers, keep first occurrence
    seen = set()
    ordered = []
    for s in steps:
        if s["num"] in seen:
            continue
        seen.add(s["num"])
        ordered.append(s)
    ordered.sort(key=lambda x: x["num"])
    if len(ordered) < 2:
        return [], []
    entities, relations = [], []
    for i, s in enumerate(ordered, 1):
        sid = s["span"]["id"]
        entities.append({
            "id": f"E{i}", "label": s["label"], "type": "process", "panel": "a",
            "shape": "round",
            "source_refs": [{"span": sid, "quote": s["span"]["text"][:500]}],
        })
    num_to_id = {s["num"]: f"E{i}" for i, s in enumerate(ordered, 1)}
    for i in range(len(ordered) - 1):
        a, b = ordered[i], ordered[i + 1]
        relations.append({
            "id": f"R{len(relations)+1}", "from": num_to_id[a["num"]], "to": num_to_id[b["num"]],
            "type": "flow", "source_refs": [{"span": b["span"]["id"],
                                             "quote": b["span"]["text"][:400]}],
        })
    for fb in feedback:
        if fb["to_num"] in num_to_id and fb["from_num"] in num_to_id:
            relations.append({
                "id": f"R{len(relations)+1}", "from": num_to_id[fb["from_num"]],
                "to": num_to_id[fb["to_num"]], "type": "flow",
                "label": "repeat",
                "source_refs": [{"span": fb["span"]["id"], "quote": fb["span"]["text"][:400]}],
            })
    return entities, relations


PROCESS_TAILS = {
    "transcription", "expression", "activity", "signaling", "phosphorylation",
    "activation", "inhibition", "degradation", "secretion", "production",
    "survival", "proliferation", "apoptosis", "migration", "translation",
    "localization", "accumulation", "metabolism", "synthesis", "transport",
    "growth", "formation", "differentiation",
}
COMPARTMENT_WORDS = {
    "plasma membrane", "cell membrane", "nucleus", "nucleolus", "cytoplasm",
    "cytosol", "mitochondria", "mitochondrial matrix", "endoplasmic reticulum",
    "golgi", "lysosome", "endosome", "extracellular space", "secretory vesicles",
}
_LOC_TAIL = re.compile(r"^(.+?)\s+(?:in|within|at|on|into)\s+the\s+"
                       r"([A-Za-z][A-Za-z0-9 \-]{2,34})$", re.I)


def _refine_entities(entities, relations):
    """Merge '<Entity> transcription'-style labels and trim localization tails."""
    by_key = {norm_key(e["label"]): e for e in entities}
    remap = {}
    kept = []
    for e in entities:
        label = e["label"]
        target = None
        m = _LOC_TAIL.match(label)
        if m and norm_text(m.group(2)).lower() in COMPARTMENT_WORDS:
            base = m.group(1).strip()
            be = by_key.get(norm_key(base))
            if be is not None and be is not e:
                target = be
            else:
                e["label"] = base
                e["type"] = guess_type(base)
                by_key[norm_key(base)] = e
                label = base
        if target is None:
            m = re.match(r"^(?:the\s+)?(?:expression|transcription|translation|activity|"
                         r"levels?|phosphorylation|protein\s+levels?|mrna\s+levels?)\s+of\s+(.+)$",
                         label, re.I)
            if m:
                be = by_key.get(norm_key(m.group(1).strip()))
                if be is not None and be is not e:
                    target = be
            if target is None:
                m = re.match(r"^(.+?)\s+(?:expression|transcription|activity|levels?|"
                             r"phosphorylation|protein|mrna)$", label, re.I)
                if m:
                    be = by_key.get(norm_key(m.group(1).strip()))
                    if be is not None and be is not e:
                        target = be
        if target is None:
            low = label.lower()
            for suffix in PROCESS_TAILS:
                if low.endswith(" " + suffix):
                    base = label[: -(len(suffix) + 1)].strip()
                    be = by_key.get(norm_key(base))
                    if be is not None and be is not e:
                        target = be
                        break
        if target is not None:
            remap[e["id"]] = target["id"]
            for a in [label, e["label"]]:
                if a and a != target["label"] and a not in target.setdefault("aliases", []):
                    target["aliases"].append(a)
            target["source_refs"] = (target.get("source_refs") or []) + [
                r for r in (e.get("source_refs") or [])
                if r.get("span") not in {x.get("span") for x in (target.get("source_refs") or [])}]
            continue
        kept.append(e)
    if remap:
        for r in relations:
            r["from"] = remap.get(r["from"], r["from"])
            r["to"] = remap.get(r["to"], r["to"])
        relations = [r for r in relations if r["from"] != r["to"]]
        seen = set()
        uniq = []
        for r in relations:
            key = (r["from"], r["to"], r["type"])
            if key in seen:
                continue
            seen.add(key)
            uniq.append(r)
        relations = uniq
    return kept, relations


def _is_flow_task(case: dict, task_md: str) -> bool:
    blob = " ".join([str(first_value(case, ["task_type", "figure_type", "drawing_type"], "") or ""),
                     task_md[:5000]]).lower()
    return bool(re.search(r"flow\s*chart|flowchart|workflow|protocol|procedure|steps?|"
                          r"流程|步骤|操作", blob))


def bootstrap_plan(materials: dict) -> dict:
    case = materials.get("case", {})
    task_md = materials.get("task_md", "")
    book = CandidateBook()
    material_spans = [s for s in materials.get("spans", [])
                      if s.get("kind") not in ("table", "task")]
    used_task_text = False
    if not material_spans:
        material_spans = [s for s in materials.get("spans", []) if s.get("kind") == "task"]
        used_task_text = bool(material_spans)
    for span in material_spans:
        extract_from_span(span, book)

    entities, id_map = [], {}
    for i, (key, e) in enumerate(sorted(book.entities.items(), key=lambda kv: -kv[1]["_score"]), 1):
        eid = f"E{i}"
        id_map[key] = eid
        entities.append({"id": eid, "label": e["label"], "type": e["type"],
                         "aliases": e["aliases"][:6], "panel": "a",
                         "source_refs": e["mentions"][:4]})
    relations = []
    for j, r in enumerate(book.relations, 1):
        fa, tb = norm_key(r["from_label"]), norm_key(r["to_label"])
        if fa not in id_map or tb not in id_map:
            continue
        relations.append({"id": f"R{j}", "from": id_map[fa], "to": id_map[tb],
                          "type": r["type"], "source_refs": r["source_refs"]})
    flow_mode = _is_flow_task(case, task_md)
    if flow_mode:
        f_entities, f_relations = extract_flow_steps(materials)
        if len(f_entities) >= 2:
            offset = len(entities)
            for k, e in enumerate(f_entities, 1):
                e["id"] = f"E{offset + k}"
            remap = {f"E{k}": f"E{offset + k}" for k in range(1, len(f_entities) + 1)}
            for r in f_relations:
                r["from"] = remap.get(r["from"], r["from"])
                r["to"] = remap.get(r["to"], r["to"])
            # drop relation-extracted entities that are substrings of a step label
            entities.extend(f_entities)
            relations = [r for r in relations
                         if not any(f["from"] == r["from"] and f["to"] == r["to"]
                                    for f in f_relations)] + f_relations
    # Globally unique, stable ids after merging extraction paths.
    valid = {e["id"] for e in entities}
    relations = [r for r in relations if r.get("from") in valid and r.get("to") in valid
                 and r.get("from") != r.get("to")]
    emap = {}
    for i, e in enumerate(entities, 1):
        emap[e["id"]] = f"E{i}"
    for e in entities:
        e["id"] = emap[e["id"]]
    for r in relations:
        r["from"] = emap[r["from"]]
        r["to"] = emap[r["to"]]
    seen_rel = set()
    uniq_rel = []
    for r in relations:
        key = (r["from"], r["to"], r["type"])
        if key in seen_rel:
            continue
        seen_rel.add(key)
        uniq_rel.append(r)
    relations = uniq_rel
    for j, r in enumerate(relations, 1):
        r["id"] = f"R{j}"
    entities, relations = _refine_entities(entities, relations)
    emap2 = {e["id"]: f"E{i}" for i, e in enumerate(entities, 1)}
    for e in entities:
        e["id"] = emap2[e["id"]]
    for r in relations:
        r["from"] = emap2.get(r["from"], r["from"])
        r["to"] = emap2.get(r["to"], r["to"])
    for j, r in enumerate(relations, 1):
        r["id"] = f"R{j}"
    # Compartments -> groups
    comp = extract_compartments(materials, entities)
    groups = []
    glabel_to_id = {}
    group_by_label = {}
    for e in entities:
        for comp_label, ref in comp["members"].get(e["id"], {}).items():
            if comp_label not in group_by_label:
                gid = f"G{len(groups)+1}"
                glabel_to_id[comp_label] = gid
                g = {"id": gid, "label": comp_label, "kind": "compartment",
                     "panel": "a", "members": [],
                     "source_refs": [{"span": ref.get("span"), "quote": ref.get("quote")}]}
                groups.append(g)
                group_by_label[comp_label] = g
            group_by_label[comp_label]["members"].append(e["id"])
    # Containment relations -> groups when the parent has no other relations
    degree = {}
    for r in relations:
        degree[r["from"]] = degree.get(r["from"], 0) + 1
        degree[r["to"]] = degree.get(r["to"], 0) + 1
    used_parents = set()
    for r in relations:
        if r["type"] in ("contains", "part_of"):
            parent, child = (r["from"], r["to"]) if r["type"] == "contains" else (r["to"], r["from"])
            if degree.get(parent, 0) <= 1 and parent not in used_parents:
                pe = next((e for e in entities if e["id"] == parent), None)
                if not pe:
                    continue
                if pe["label"] not in glabel_to_id:
                    gid = f"G{len(groups)+1}"
                    glabel_to_id[pe["label"]] = gid
                    groups.append({"id": gid, "label": pe["label"], "kind": "complex",
                                   "panel": "a", "members": [],
                                   "source_refs": pe["source_refs"][:1]})
                groups[glabel_to_id[pe["label"]]]["members"].append(child)
                used_parents.add(parent)
    # Attach group membership to entities.
    for e in entities:
        for g in groups:
            if e["id"] in g["members"]:
                e["group"] = g["id"]
    # A parent entity that became a group label is represented by the group
    # itself; remove the redundant node and any relation that touched it.
    container_ids = set()
    for g in groups:
        for e in entities:
            if e["label"] == g["label"] and e["id"] not in {m for gg in groups for m in gg["members"]}:
                container_ids.add(e["id"])
    if container_ids:
        relations = [r for r in relations if r["from"] not in container_ids and r["to"] not in container_ids]
        entities = [e for e in entities if e["id"] not in container_ids]
    for e in entities:
        e.pop("_container_of", None)

    charts = plan_charts(materials, detect_chart_type(case, task_md))
    ident = materials.get("identity", {})
    title = ident.get("title") or first_value(case, ["figure_title", "caption"], None)
    panels = []
    if entities:
        panels.append({"id": "a", "title": "Entity relationships" if not title else None})
    for ch in charts:
        if ch["panel"] not in {p["id"] for p in panels}:
            panels.append({"id": ch["panel"], "title": ch.get("title")})
    plan = {
        "schema": "scidraw.plan/1.0",
        "case_id": ident.get("case_id"),
        "status": "draft",
        "figure": {
            "title": title,
            "width_mm": materials.get("constraints", {}).get("width_mm") or 180,
            "direction": ("TB" if (flow_mode or re.search(r"flow\s*chart|flowchart|workflow|"
                                                          r"protocol|procedure|流程|步骤", task_md, re.I))
                          else "LR"),
            "font_family": materials.get("constraints", {}).get("font_family") or "DejaVu Sans",
            "base_font_pt": 8,
            "palette": materials.get("constraints", {}).get("palette") or "okabe_ito",
            "journal": materials.get("constraints", {}).get("journal"),
            "edge_labels": "none",
            "caption": None,
        },
        "panels": panels or [{"id": "a", "title": None}],
        "entities": entities,
        "relations": relations,
        "groups": groups,
        "charts": charts,
        "omissions": [],
        "expected_entities": expected_entities(case),
        "curation": {
            "state": "draft",
            "todo": [
                "Read materials_digest.md. Confirm every entity/relation appears in the cited quote.",
                "Add missing entities/relations from the task workorder, each with a span id + exact quote.",
                "Remove wrong direction, wrong sign, or invented items. Resolve conflicts.",
                "Represent containment/part-of with groups (kind=compartment/complex), not arrows.",
                "For every chart, confirm table id, x column, series columns, and units match the data table.",
                "Fill omissions with a reason for expected entities that should not be drawn.",
            ],
            "warnings": [],
        },
        "uncertainty": [],
        "notes": [],
        "created_at": utcnow(),
    }
    # Candidate pool for curation (not drawn unless accepted).
    candidate_entities = [
        {"label": e["label"], "type": e["type"],
         "span": e["mentions"][0]["span"] if e["mentions"] else None,
         "quote": e["mentions"][0]["quote"] if e["mentions"] else None}
        for e in sorted(book.entities.values(), key=lambda x: -x["_score"])
        if norm_key(e["label"]) and len(e["label"]) <= 40
    ][:80]
    candidate_relations = [
        {"from": r["from_label"], "to": r["to_label"], "type": r["type"], "via": r["via"],
         "span": r["source_refs"][0]["span"], "quote": r["source_refs"][0]["quote"]}
        for r in book.relations
    ][:120]
    plan["candidates"] = {"entities": candidate_entities, "relations": candidate_relations}
    plan["stats"] = {"entities": len(entities), "relations": len(relations),
                     "groups": len(groups), "charts": len(charts),
                     "spans": len(materials.get("spans", [])),
                     "tables": len(materials.get("tables", []))}
    if used_task_text:
        plan["uncertainty"].append({
            "code": "TASK_TEXT_AS_SOURCE",
            "message": "No material files yielded text; the workorder/task.md was used as the "
                       "only text source. Confirm that its statements are the intended source."})
    if not entities and not charts:
        plan["curation"]["warnings"].append(
            "No entity/relation candidates were found. The agent must extract them manually "
            "from materials_digest.md; do not invent content.")
    return plan


def write_draft(work_dir: str) -> dict:
    work = Path(work_dir)
    materials = json_load(work / "materials.json", None)
    if materials is None:
        raise SystemExit("materials.json missing: run intake first")
    plan = bootstrap_plan(materials)
    json_dump(work / "plan.draft.json", plan)
    if not (work / "plan.json").exists():
        json_dump(work / "plan.json", plan)
        write_text(work / "PLAN_README.md", plan_readme(plan))
    return plan


def plan_readme(plan: dict) -> str:
    return f"""# plan.json — the only file you should edit

This is a draft plan generated from source spans. It is the semantic source of
truth for the figure. Geometry is computed automatically; do not hand-place
elements unless you add `x`/`y`/`w`/`h` overrides to a node.

Stats: {plan.get('stats')}

## Required fields per item
- entity: `id`, `label`, `type`, `panel`, `source_refs` (list of
  `{{"span":"S0001","quote":"..."}}` or `{{"file":"...","quote":"..."}}`).
  `group` is optional (group id).
- relation: `id`, `from`, `to` (entity ids), `type` (see assets/vocab.json),
  `source_refs`. Never draw containment as an arrow: use a group.
- group: `id`, `label`, `kind` (compartment/complex/process/condition),
  `members` (entity ids), `panel`, `source_refs`.
- chart: `id`, `panel`, `type` (bar/line/scatter/dot/heatmap), `table` (T id),
  `x` (column name), `series` (`column`, `name`, `unit`), `x_label`, `y_label`,
  `y_unit`, `color_by` (category/series), `data_source`.

## Curation checklist
1. Read `materials_digest.md`. Every quote you keep must exist in the cited span.
2. Check relation direction and sign (activation vs inhibition) against the sentence;
   passive voice ("B is activated by A") means A -> B.
3. Do not add genes, concentrations, timepoints or units that are not in the material.
4. If two sources conflict, keep both only with distinct conditions, or record the
   conflict in `uncertainty` and omit the disputed edge.
5. Put impossible-to-draw expected entities into `omissions` with a reason.
6. Set `curation.state` to `curated` when done.
"""
