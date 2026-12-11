"""Reviewed declarative adapter presets for known sites. Data only, validated like any adapter.

jjwxc.net (Jinjiang): built 2026-12-10 from the public pages of 逐玉 (novelid 6618693): the novel page
(schema.org microdata, chapter table) and free chapter 1. robots.txt allows these paths for all agents.
VIP chapters carry no href (only rel to my.jjwxc.net) and a red [VIP] marker: they are listed as locked and
never fetched. qidian.com has no preset: its robots.txt disallows AI crawlers and www.qidian.com answers
with an anti-bot script, so it needs a licensed feed (Yuewen) instead of page parsing.
"""

JJWXC = {
    "encoding": "gb18030",
    "blocked_markers": ["请登录后阅读", "您还没有登录", "该章节为VIP章节"],
    "novel": {
        "title": {"css": "h1[itemprop=name]"},
        "author": {"css": "span[itemprop=author]"},
        "description": {"css": "div[itemprop=description]"},
        "genres": {"css": "span[itemprop=genre]"},
        "cover": {"css": "img[itemprop=image]", "attr": "src"},
        "status": {"css": "span[itemprop=updataStatus]", "map": {"连载": "ongoing", "完结": "completed"}},
        "external_id_regex": "novelid=(\\d+)",
        "use_jsonld": True,
    },
    "chapter_list": {
        "mode": "toc",
        "item": {"css": "tr[itemprop=chapter]"},
        "title": {"css": "a[itemprop=url]"},
        "link_attr_fallback": "rel",
        "locked": {"xpath": ".//font[@color='red']"},
        "number": {"xpath": "./td[1]"},
    },
    "chapter": {
        "title": {"css": "h2"},
        "content": {"css": "#paragraph_comment_content"},
        "paragraph_mode": "br",
        "remove": ["#note_danmu_wrapper", ".readsmall"],
        "next_chapter": {"xpath": "//a[contains(., '下一章')]", "attr": "href", "max_pages": 200},
        "min_cjk_ratio": 0.3,
    },
}

PRESETS: dict[str, dict] = {
    "jjwxc.net": {
        "adapter": JJWXC,
        "source": {"allowed_paths": ["/onebook.php"], "rate_limit_per_minute": 6, "max_concurrency": 1,
                   "respect_robots_txt": True, "roles": ["metadata", "text"]},
        "notes": "Free chapters only; VIP chapters stay locked (no login, no purchase automation).",
    },
}
