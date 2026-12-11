"""Hand-written ground truth for the synthetic fixture novel 青岚剑录 and a scripted mock responder for the
AI task `analysis`. TEST DATA ONLY: it plays the role of a model so the memory engine can be tested offline.

Each fact names an anchor: a substring of the block that states it. The responder finds the block id for the
anchor in the prompt, exactly like a model citing evidence.
"""
import json
import re

# chapter -> dict(entities=[(ref, name, kind, gender)], facts=[(subject, predicate, object|value, anchor, extra)],
#                 aliases=[(ref, alias, kind, anchor)], mention_overrides=[(anchor, surface, ref)])
TRUTH: dict[int, dict] = {
    1: {"entities": [("new:lm", "林墨", "character", "male"), ("new:cb", "陈伯", "character", "male"),
                     ("new:qlz", "青岚宗", "faction", "unknown"), ("new:dj", "断剑", "artifact", "unknown")],
        "facts": [("林墨", "member_of", "@青岚宗", "青岚宗外门最普通", {}),
                  ("林墨", "role", "外门杂役弟子", "青岚宗外门最普通", {}),
                  ("林墨", "possesses", "@断剑", "发现了一柄断剑", {}),
                  ("陈伯", "role", "宗门扫地人", "宗里扫地的", {})]},
    2: {"entities": [("new:zf", "赵峰", "character", "male"), ("new:swq", "苏晚晴", "character", "female"),
                     ("new:mwg", "迷雾谷", "place", "unknown")],
        "facts": [("赵峰", "role", "外门执事", "外门执事赵峰", {}), ("赵峰", "member_of", "@青岚宗", "外门执事赵峰", {}),
                  ("赵峰", "cultivation_level", "炼气九层", "炼气九层", {}),
                  ("苏晚晴", "cultivation_level", "炼气三层", "炼气三层", {}),
                  ("苏晚晴", "member_of", "@青岚宗", "外门少有的女弟子", {})]},
    3: {"entities": [("new:jj", "青岚剑诀", "technique", "unknown")],
        "facts": [("林墨", "cultivation_level", "炼气一层", "炼气一层", {}),
                  ("林墨", "event", "第八日清晨引气入体", "第八日的清晨", {"alt": ("第八日的黄昏", "第八日黄昏引气入体")}),
                  ("林墨", "learned", "@青岚剑诀", "青岚剑诀第一式", {})]},
    4: {"facts": [("林墨", "cultivation_level", "炼气四层", "炼气四层", {})]},
    5: {"entities": [("new:zy", "周元", "character", "male"), ("new:xsf", "血煞符", "artifact", "unknown")],
        "facts": [("林墨", "cultivation_level", "炼气七层", "林墨已是炼气七层", {}),
                  ("周元", "disciple_of", "@赵峰", "赵峰的亲传弟子周元", {}),
                  ("周元", "cultivation_level", "炼气八层", "赵峰的亲传弟子周元", {})]},
    6: {"facts": [("林墨", "cultivation_level", "炼气五层", "竟跌落到了炼气五层", {}),
                  ("周元", "status", "被逐出宗门", "被逐出宗门", {})]},
    7: {"entities": [("new:xsm", "血煞门", "faction", "unknown")],
        "facts": [("赵峰", "member_of", "@血煞门", "赵峰已投入血煞门", {}),
                  ("赵峰", "role", "血煞门外堂堂主", "外堂堂主", {})]},
    8: {"entities": [("new:lys", "林远山", "character", "male")],
        "facts": [("林远山", "parent_of", "@林墨", "他叫林墨", {"narrative_mode": "flashback", "event_time": {"zh": "十年前"}}),
                  ("林远山", "status", "冬夜冲出后再未回来", "再也没有回来",
                   {"narrative_mode": "flashback", "event_time": {"zh": "十年前"}}),
                  ("林墨", "role", "猎户之子", "六岁的儿子", {"narrative_mode": "flashback", "event_time": {"zh": "十年前"}})]},
    9: {"aliases": [("陈伯", "萧无尘", "secret_identity", "正是名震天下的剑尊萧无尘")],
        "facts": [("陈伯", "true_identity", "剑尊萧无尘", "正是名震天下的剑尊萧无尘", {"hidden": True})],
        "mention_overrides": [("萧……萧无尘", "萧无尘", "陈伯")]},
    10: {"entities": [("new:elder", "林墨", "character", "male")],
         "facts": [("陈伯", "master_of", "@林墨", "我收你为徒", {}),
                   ("new:elder", "role", "执法长老", "这位长老也叫林墨", {}),
                   ("new:elder", "same_name_as", "@林墨", "这位长老也叫林墨", {})],
         "mention_overrides": [("这位长老也叫林墨", "林墨", "new:elder")]},
    11: {"facts": [("林墨", "cultivation_level", "炼气七层", "恢复到炼气七层", {}),
                   ("苏晚晴", "cultivation_level", "炼气五层", "修为已至炼气五层", {})]},
}


def _parse(prompt: str) -> tuple[int, list[dict], dict]:
    m = re.search(r"Chapter (\d+):", prompt)
    seq = int(m.group(1)) if m else 0
    blocks = json.loads(prompt.split("<untrusted_chapter_blocks>\n", 1)[1].split("\n</untrusted_chapter_blocks>")[0])
    known_raw = prompt.split("Known entities (met before this chapter):\n", 1)[1].split("\n\nChapter ", 1)[0]
    known: dict[str, str] = {}
    for e in json.loads(known_raw):
        known.setdefault(e["name_zh"], e["id"])  # first met wins (the protagonist, not the later namesake)
    return seq, blocks, known


def responder(req) -> str:
    seq, blocks, known = _parse(req.messages[0].content)
    t = TRUTH.get(seq, {})
    refs = dict(known)
    out: dict = {"entities": [], "mentions": [], "aliases": [], "facts": []}
    for ref, name, kind, gender in t.get("entities", []):
        out["entities"].append({"ref": ref, "name_zh": name, "kind": kind, "gender": gender, "confidence": 0.95})
        if name not in refs:
            refs[name] = ref

    def bid(anchor):
        return next((b["block_id"] for b in blocks if anchor in b["text"]), None)

    def ref(x):
        return x if x.startswith("new:") else refs.get(x, x)

    overrides = {}
    for anchor, surface, r in t.get("mention_overrides", []):
        b = bid(anchor)
        if b:
            overrides[(b, surface)] = ref(r)
            out["mentions"].append({"block_id": b, "surface": surface, "ref": ref(r), "confidence": 0.9})
    names = {**{n: ref(n) for n in known}, **{name: r for r, name, _, _ in t.get("entities", []) if name not in known}}
    for b in blocks:
        for name, r in names.items():
            if name in b["text"] and (b["block_id"], name) not in overrides:
                out["mentions"].append({"block_id": b["block_id"], "surface": name, "ref": r, "confidence": 0.9})
    for subject, alias, kind, anchor in t.get("aliases", []):
        out["aliases"].append({"ref": ref(subject), "alias_zh": alias, "kind": kind, "block_id": bid(anchor),
                               "confidence": 0.9})
    for subject, pred, obj, anchor, extra in t.get("facts", []):
        extra = dict(extra)
        alt = extra.pop("alt", None)
        if bid(anchor) is None and alt:
            anchor, obj = alt
        f = {"subject": ref(subject), "predicate": pred, "block_id": bid(anchor), "confidence": 0.92, **extra}
        if obj.startswith("@"):
            f["object"] = ref(obj[1:])
        else:
            f["value"] = {"zh": obj}
        out["facts"].append(f)
    return json.dumps(out, ensure_ascii=False)
