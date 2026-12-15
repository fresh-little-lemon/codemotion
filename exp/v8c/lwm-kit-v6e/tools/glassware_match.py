"""Map a caption entity name to the kit builder that should represent it.

Order matters: the most specific noun wins. Anything not listed returns None and is left to the agent
(non-containers such as slides, stirring rods and capillary tubes are deliberately unmapped).
"""
import re

RULES = [
    (r"\bvolumetric\b",                       "createVolumetricFlask"),
    (r"\bseparatory\b",                        "createSeparatoryFunnel"),
    (r"\b(dropping|addition).{0,3}funnel\b",   "createSeparatoryFunnel"),
    (r"\btest.?tubes?\b",                      "createTestTube"),
    (r"\b(vial|sample.?vial|dropper.?bottle)\b", "createVial"),
    (r"\bpetri\b|\bshallow.{0,10}dish\b",    "createPetriDish"),
    (r"\bgraduated.{0,3}cylinder\b",           "createGraduatedCylinder"),
    (r"\b(erlenmeyer|conical.{0,3}flask)\b",   "createFlask"),
    (r"\bround.{0,12}(bottom|flask)\b",        "createRoundFlask"),
    (r"\bbeaker\b",                            "createBeaker"),
    (r"\breagent.?bottle\b",                   "createFlask"),
    (r"\bfunnel\b",                            "createFunnel"),
    (r"\b(burette|condenser)\b",               "createGlassTube"),
    (r"\b(glass|thin|long|vertical|capillary).{0,6}tube\b", "createGlassTube"),
]


def match_component(name):
    n = (name or "").lower()
    for pat, comp in RULES:
        if re.search(pat, n):
            return comp
    return None


# Size class (v6e-beta). A caption often names the size ("large glass beaker", "short glass test
# tubes"); the builder default is a mid-size vessel, so without a hint a "large" beaker gets built at
# the default and reads as the wrong object.
_LARGE = re.compile(r"\b(large|big|wide|broad|tall|huge|bulk)\b|\b(500|1000|2000).{0,3}ml\b", re.I)
_SMALL = re.compile(r"\b(small|tiny|mini|short|narrow|little)\b|\b(10|25|50).{0,3}ml\b", re.I)


def extract_size_hint(name):
    """Return 'large' / 'small' / None for one caption entity name."""
    n = (name or "").lower()
    if _LARGE.search(n):
        return "large"
    if _SMALL.search(n):
        return "small"
    return None
