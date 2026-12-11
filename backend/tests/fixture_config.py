"""Adapter configuration for the bundled synthetic fixture site (written by hand from the fixture HTML)."""
FIXTURE_DOMAIN = "novel-fixture.test"
FIXTURE_NOVEL_URL = f"https://{FIXTURE_DOMAIN}/book/1001/index.html"

FIXTURE_ADAPTER_CONFIG = {
    "fixture_root": "site_v1",
    "blocked_markers": ["请登录后阅读"],
    "novel": {
        "title": {"css": "h1.book-title"},
        "author": {"css": "p.author", "regex": "作者[：:]\\s*(.+)"},
        "description": {"css": "div.intro"},
        "genres": {"css": "p.genre", "regex": "分类[：:]\\s*(.+)"},
        "cover": {"css": "img.cover", "attr": "src"},
        "status": {"css": "p.status", "map": {"连载": "ongoing", "完结|完本": "completed"}},
        "external_id_regex": "/book/(\\d+)/",
    },
    "chapter_list": {
        "item": {"css": "ul.chapter-list li.chapter"},
        "volume": {"css": "ul.chapter-list li.volume"},
        "locked": {"css": "span.vip"},
        "title": {"css": "a"},
        "next_page": {"css": "div.pages a.next", "attr": "href"},
    },
    "chapter": {
        "title": {"css": "h1.chapter-title"},
        "content": {"css": "#content"},
        "paragraph_mode": "p",
        "remove": [".ad"],
        "remove_text_patterns": ["^请收藏本站"],
        "next_page": {"css": "a#next_part", "attr": "href"},
        "same_chapter_regex": "_\\d+\\.html$",
        "incomplete_markers": ["本章未完"],
        "next_chapter": {"css": "a#next_chapter", "attr": "href", "max_pages": 500},
    },
    # Regression fixtures: three authorized sample chapters, two of them split over two pages.
    "fixture_tests": [
        {"url": f"https://{FIXTURE_DOMAIN}/book/1001/1.html", "title_contains": "断剑", "min_paragraphs": 8,
         "pages": 1, "first_paragraph_contains": "青岚山下", "last_paragraph_contains": "将改变他的一生",
         "must_not_contain": ["广告", "请收藏本站", "首页", "下一章"]},
        {"url": f"https://{FIXTURE_DOMAIN}/book/1001/2.html", "title_contains": "外门", "min_paragraphs": 9,
         "pages": 2, "first_paragraph_contains": "青岚宗分内外两门", "last_paragraph_contains": "一缕微弱的灵气",
         "must_not_contain": ["本章未完", "下一页"]},
        {"url": f"https://{FIXTURE_DOMAIN}/book/1001/5.html", "title_contains": "大比", "min_paragraphs": 8,
         "pages": 2, "first_paragraph_contains": "外门大比", "last_paragraph_contains": "倒在了擂台上",
         "must_not_contain": ["本章未完"]},
    ],
}

# Same site without a usable TOC: metadata from JSON-LD, chapters found by following "下一章" links.
NEXTLINK_ADAPTER_CONFIG = {
    **{k: v for k, v in FIXTURE_ADAPTER_CONFIG.items() if k not in ("novel", "chapter_list", "fixture_tests")},
    "fixture_root": "site_nextlink",
    "novel": {"title": {"css": "h1.book-title"}, "use_jsonld": True,
              "declared_chapter_count": {"css": "p.count"}, "external_id_regex": "/book/(\\d+)/"},
    "chapter_list": {"mode": "next_link", "first_chapter": {"css": "a.start", "attr": "href"}},
}
