"""
RESQ checklist: what a dispatcher needs from the caller, and how sure we are of each piece.
Used by the live voice agent (to decide what to ask next), the text pipeline and the dashboard.
States: missing -> unclear / conflicting -> collected -> confirmed.
"""
import difflib
import re
from typing import Dict, Optional

from backend.models.enums import IncidentCategory, VerificationStatus

# Asked in this order: what happened, danger to life, place, people hurt, then the rest
ORDER = ["what_happened", "danger", "location", "injuries", "caller_on_scene", "callback"]
REQUIRED = ORDER[:-1]
LABELS = {
    "what_happened": "What happened",
    "danger": "Immediate danger",
    "location": "Exact place",
    "injuries": "People hurt",
    "caller_on_scene": "Caller at the scene?",
    "callback": "Callback number",
}
OPEN_STATES = ("missing", "unclear", "conflicting")

# How to ask about each detail (the agent words it in the caller's language)
FIELD_HINTS = {
    "what_happened": "Ask what is happening right now.",
    "danger": "Ask about danger to life: is anyone trapped, unconscious, not breathing, is there fire, smoke or gas?",
    "location": "Ask for the area and a nearby landmark: a shop, signal, bus stop, temple or school.",
    "injuries": "Ask whether anyone is hurt and roughly how many. 'Unknown' is an acceptable answer.",
    "caller_on_scene": "Ask whether the caller is at the place right now or reporting from somewhere else.",
    "callback": "Ask for a phone number to call back, only once, and don't hold anything up for it.",
}

# Follow-up questions that fit each kind of emergency
QUESTION_GUIDE = {
    IncidentCategory.ROAD_ACCIDENT: "Is anyone trapped in a vehicle? Is anyone bleeding or not moving? Which vehicles? Is the road blocked?",
    IncidentCategory.MEDICAL_EMERGENCY: "Is the person awake? Are they breathing normally? Roughly how old? Any heavy bleeding? What happened just before?",
    IncidentCategory.FIRE_HAZARD: "Is anyone trapped inside? What is burning: a house, shop, vehicle? Is it spreading? Is there heavy smoke?",
    IncidentCategory.STRUCTURAL_COLLAPSE: "Is anyone trapped under the debris? How many? Any gas smell or broken electric lines?",
    IncidentCategory.INDUSTRIAL_LEAK: "What does it smell like? Is anyone feeling unwell? Any fire or sparks nearby? Have people moved away?",
    IncidentCategory.CRIMINAL_VIOLENCE: "Are you safe where you are? Is the attacker still there? Any weapon? Is anyone hurt?",
    IncidentCategory.NATURAL_DISASTER: "How high is the water? Is anyone stranded? Any children, elderly or disabled people? Any live electric wires?",
    IncidentCategory.OTHER: "What exactly is happening? Is anyone in danger right now?",
}

# Known Chennai places, so a spoken place can be told apart from a vague one ("near the bridge")
PLACES = [
    "anna nagar", "anna salai", "mount road", "t nagar", "t. nagar", "thyagaraya nagar", "pondy bazaar", "kodambakkam",
    "vadapalani", "ashok nagar", "kk nagar", "k.k. nagar", "saidapet", "guindy", "adyar", "besant nagar", "thiruvanmiyur",
    "velachery", "tambaram", "chromepet", "pallavaram", "porur", "valasaravakkam", "koyambedu", "arumbakkam", "aminjikarai",
    "kilpauk", "egmore", "nungambakkam", "mylapore", "triplicane", "royapettah", "teynampet", "alwarpet", "mandaveli",
    "santhome", "marina", "marina beach", "elliot beach", "parrys", "george town", "broadway", "chennai central",
    "central station", "egmore station", "royapuram", "tondiarpet", "washermanpet", "perambur", "kolathur", "villivakkam",
    "ambattur", "avadi", "anna flyover", "gemini flyover", "gemini", "kathipara", "kathipara junction", "airport",
    "meenambakkam", "nanganallur", "medavakkam", "pallikaranai", "sholinganallur", "omr", "old mahabalipuram road",
    "ecr", "east coast road", "perungudi", "thoraipakkam", "siruseri", "kelambakkam", "madipakkam", "west mambalam",
    "mambalam", "nandanam", "cit nagar", "kotturpuram", "raja annamalaipuram", "ra puram", "virugambakkam",
    "saligramam", "ekkattuthangal", "ashok pillar", "kasi theatre", "liberty", "spencer plaza", "lic building",
    "rajiv gandhi government general hospital", "government general hospital", "stanley hospital", "apollo hospital",
    "kilpauk medical college", "iit madras", "anna university", "loyola college", "vandalur", "padi", "mogappair",
    "thirumangalam", "shenoy nagar", "chetpet", "purasaiwalkam", "otteri", "ayanavaram", "madhavaram", "red hills",
    "manali", "ennore", "tiruvottiyur", "poonamallee", "maduravoyal", "alandur", "st thomas mount", "kodungaiyur",
    "vyasarpadi", "pulianthope", "chintadripet", "chepauk", "nungambakkam high road", "cathedral road", "poes garden",
    "greams road", "kamarajar salai", "rajaji salai", "100 feet road", "inner ring road", "outer ring road", "gst road",
    "grand southern trunk road", "jawaharlal nehru road", "arcot road", "poonamallee high road", "periyar ev road",
    "அண்ணா மேம்பாலம்", "அண்ணா நகர்", "தி நகர்", "தி.நகர்", "வடபழனி", "கோயம்பேடு", "எழும்பூர்", "மெரினா", "அடையார்",
    "வேளச்சேரி", "தாம்பரம்", "கிண்டி", "சைதாப்பேட்டை", "மைலாப்பூர்", "பெசன்ட் நகர்", "போரூர்", "அம்பத்தூர்",
]
_ONE_WORD = [p for p in PLACES if " " not in p and len(p) >= 5]
_GENERIC = {"near", "here", "there", "road", "street", "bridge", "flyover", "signal", "junction", "shop", "building",
            "house", "school", "temple", "hospital", "market", "bus", "stop", "station", "area", "place", "corner"}


def known_place(text: Optional[str]) -> Optional[str]:
    """The known place a description mentions, allowing small spelling slips; None if none."""
    if not text:
        return None
    t = text.lower()
    for p in sorted(PLACES, key=len, reverse=True):
        if p in t:
            return p
    for word in re.findall(r"[a-z]{5,}", t):
        if word in _GENERIC:
            continue
        close = difflib.get_close_matches(word, _ONE_WORD, n=1, cutoff=0.85)
        if close:
            return close[0]
    return None


def _location(inc) -> Dict:
    loc = inc.locations.incident_location
    if loc.verification_status == VerificationStatus.INDEPENDENTLY_VERIFIED:
        return {"state": "confirmed", "value": loc.description, "why": "Confirmed on the map by an operator"}
    if loc.verification_status == VerificationStatus.MISSING:
        return {"state": "missing", "value": None, "why": "No place given yet"}
    place = known_place(" ".join(filter(None, [loc.description, loc.search_query])))
    if place or loc.latitude is not None:
        why = f"Known place: {place}" if place else "Map suggestion found"
        return {"state": "collected", "value": loc.description, "why": why + "; an operator still confirms it"}
    return {"state": "unclear", "value": loc.description, "why": "No known place name: ask for the area and a landmark"}


def evaluate(inc) -> Dict[str, Dict]:
    f = inc.fields
    confirmed = "confirmed" if inc.details_confirmed else "collected"
    out: Dict[str, Dict] = {}

    if inc.category != IncidentCategory.OTHER or "what_happened" in f:
        value = f["what_happened"].current_value if "what_happened" in f else inc.category.value
        out["what_happened"] = {"state": confirmed, "value": value, "why": ""}
    else:
        out["what_happened"] = {"state": "missing", "value": None, "why": "Type of emergency not known yet"}

    if "immediate_danger" in f:
        out["danger"] = {"state": confirmed, "value": f["immediate_danger"].current_value, "why": ""}
    else:
        out["danger"] = {"state": "missing", "value": None, "why": "Not asked about danger to life yet"}

    out["location"] = _location(inc)

    count = f.get("affected_count")
    if count is not None and count.verification_status == VerificationStatus.UNCERTAIN and not inc.details_confirmed:
        out["injuries"] = {"state": "conflicting", "value": count.current_value, "why": "The caller gave different numbers"}
    elif "reported_injuries" in f or count is not None:
        value = f["reported_injuries"].current_value if "reported_injuries" in f else f"{count.current_value} people"
        out["injuries"] = {"state": confirmed, "value": value, "why": ""}
    else:
        out["injuries"] = {"state": "missing", "value": None, "why": "Not known whether anyone is hurt"}

    caller = inc.locations.caller_location
    if caller.verification_status != VerificationStatus.MISSING:
        out["caller_on_scene"] = {"state": confirmed, "value": "No, reporting from elsewhere" if inc.locations.is_separated else "Yes", "why": ""}
    else:
        out["caller_on_scene"] = {"state": "missing", "value": None, "why": ""}

    out["callback"] = ({"state": "collected", "value": inc.caller_phone, "why": ""} if inc.caller_phone
                       else {"state": "missing", "value": None, "why": "Optional"})
    return out


def next_focus(checklist: Dict[str, Dict]) -> Optional[str]:
    """The detail to ask about next, or None when everything required is collected (time to read back)."""
    for name in REQUIRED:
        if checklist.get(name, {}).get("state") in OPEN_STATES:
            return name
    if checklist.get("callback", {}).get("state") == "missing":
        return "callback"
    return None


def describe(checklist: Dict[str, Dict]) -> str:
    """Plain-text summary for the AI: each detail, its state and why."""
    lines = []
    for name in ORDER:
        c = checklist.get(name, {})
        value = f" = {c['value']}" if c.get("value") else ""
        why = f" ({c['why']})" if c.get("why") else ""
        lines.append(f"- {LABELS[name]}: {c.get('state', 'missing').upper()}{value}{why}")
    return "\n".join(lines)
