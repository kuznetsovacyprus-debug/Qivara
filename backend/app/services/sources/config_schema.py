"""Declarative adapter configuration. Only these data structures are ever executed - never generated code."""
import re
from typing import Literal

from lxml import etree
from lxml.cssselect import CSSSelector
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

STATUS_VALUES = ("ongoing", "completed", "hiatus", "unknown")


class Selector(BaseModel):
    model_config = ConfigDict(extra="forbid")
    css: str | None = None
    xpath: str | None = None
    attr: str | None = None  # take attribute instead of text
    regex: str | None = None  # first capture group (or whole match) applied to the value
    all: bool = False  # return list of all matches
    join: str | None = None  # join list with this separator

    @model_validator(mode="after")
    def _one(self):
        if bool(self.css) == bool(self.xpath):
            raise ValueError("selector needs exactly one of css / xpath")
        if self.css:
            try:
                CSSSelector(self.css)
            except Exception as e:
                raise ValueError(f"invalid css selector {self.css!r}: {e}") from e
        if self.xpath:
            if len(self.xpath) > 300:
                raise ValueError("xpath too long")
            try:
                etree.XPath(self.xpath)
            except etree.XPathSyntaxError as e:
                raise ValueError(f"invalid xpath {self.xpath!r}: {e}") from e
        if self.regex:
            _check_regex(self.regex)
        return self


def _check_regex(r: str) -> None:
    if len(r) > 200:
        raise ValueError("regex too long")
    # Reject patterns prone to catastrophic backtracking (nested quantifiers).
    if re.search(r"\([^)]*[+*][^)]*\)[+*{]", r):
        raise ValueError(f"regex {r!r} contains nested quantifiers")
    try:
        re.compile(r)
    except re.error as e:
        raise ValueError(f"invalid regex {r!r}: {e}") from e


class StatusSelector(Selector):
    map: dict[str, Literal["ongoing", "completed", "hiatus", "unknown"]] = Field(default_factory=dict)

    @field_validator("map")
    @classmethod
    def _maprx(cls, v):
        for k in v:
            _check_regex(k)
        return v


class NextPage(Selector):
    max_pages: int = Field(50, ge=1, le=500)


class NovelRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Selector
    author: Selector | None = None
    description: Selector | None = None
    genres: Selector | None = None
    tags: Selector | None = None
    cover: Selector | None = None
    status: StatusSelector | None = None
    external_id_regex: str | None = None  # applied to the novel URL
    use_jsonld: bool = True  # fill fields the selectors miss from schema.org JSON-LD (Book/CreativeWork)
    declared_chapter_count: Selector | None = None  # chapter total shown by the site, checked against the TOC

    @field_validator("external_id_regex")
    @classmethod
    def _rx(cls, v):
        if v:
            _check_regex(v)
        return v


class ChapterListRules(BaseModel):
    """How chapters are found.
    mode "toc": a (paginated) table of contents lists chapter links.
    mode "next_link": no usable TOC; start at `first_chapter` (a link on the novel page) and follow
    chapter.next_chapter links from page to page (in-chapter continuation pages are followed first)."""
    model_config = ConfigDict(extra="forbid")
    mode: Literal["toc", "next_link"] = "toc"
    first_chapter: Selector | None = None  # next_link mode: link to chapter 1 on the novel page
    url_template: str | None = None  # e.g. "{novel_url}catalog.html"; default: the novel page itself
    item: Selector | None = None  # toc mode: selects <a> elements (or containers) for chapters
    link_attr: str = "href"
    link_attr_fallback: str | None = None  # e.g. "rel" when locked chapters carry no href (never fetched)
    number: Selector | None = None  # relative to item: chapter number shown in the TOC
    title: Selector | None = None  # relative to item; default item text
    volume: Selector | None = None  # selects volume headers in document order
    locked: Selector | None = None  # relative to item: presence marks VIP/paid chapter
    next_page: NextPage | None = None
    reverse: bool = False  # source lists newest first

    @model_validator(mode="after")
    def _mode(self):
        if self.mode == "toc" and self.item is None:
            raise ValueError("chapter_list.item is required in toc mode")
        if self.mode == "next_link" and self.first_chapter is None:
            raise ValueError("chapter_list.first_chapter is required in next_link mode")
        return self

    @field_validator("url_template")
    @classmethod
    def _tpl(cls, v):
        if v and "{" in v:
            allowed = {"{novel_url}", "{external_id}", "{origin}"}
            for m in re.findall(r"\{[^}]*\}", v):
                if m not in allowed:
                    raise ValueError(f"unknown template variable {m}")
        return v


class ChapterRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Selector | None = None
    content: Selector
    paragraph_mode: Literal["p", "br", "auto"] = "auto"
    remove: list[str] = Field(default_factory=list)  # css selectors removed before extracting text
    remove_text_patterns: list[str] = Field(default_factory=list)  # regexes for ad lines
    next_page: NextPage | None = None  # multi-page chapter continuation
    next_chapter: NextPage | None = None  # link to the following chapter (max_pages = chapters per walk)
    same_chapter_regex: str | None = None  # continuation URL must match this to be followed
    incomplete_markers: list[str] = Field(default_factory=list)  # e.g. "本章未完" without next page
    error_markers: list[str] = Field(default_factory=list)  # extra "page not found"/error texts
    min_cjk_ratio: float = Field(0.3, ge=0, le=1)  # below this the chapter is flagged unexpected_language

    @field_validator("remove")
    @classmethod
    def _css(cls, v):
        for c in v:
            CSSSelector(c)
        return v

    @field_validator("remove_text_patterns")
    @classmethod
    def _rxs(cls, v):
        for r in v:
            _check_regex(r)
        return v

    @field_validator("same_chapter_regex")
    @classmethod
    def _rx(cls, v):
        if v:
            _check_regex(v)
        return v


class FixtureTest(BaseModel):
    """Expected extraction for an authorized sample chapter; run on every adapter test (regression check)."""
    model_config = ConfigDict(extra="forbid")
    url: str
    title_contains: str | None = None
    min_paragraphs: int = Field(1, ge=1)
    pages: int | None = Field(None, ge=1)
    first_paragraph_contains: str | None = None
    last_paragraph_contains: str | None = None
    must_not_contain: list[str] = Field(default_factory=list)  # navigation, ads, watermarks

    @field_validator("url")
    @classmethod
    def _url(cls, v):
        if not v.startswith(("https://", "http://")):
            raise ValueError("fixture test url must be absolute http(s)")
        return v


class DiscoveryList(BaseModel):
    """A metadata-only listing on an approved source: ranking, new releases, completed works, genre page.
    One `item` per work; other selectors are relative to it. Unknown fields stay unknown."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    kind: Literal["ranking", "new_releases", "completed", "genre", "adaptations"] = "ranking"
    url: str
    item: Selector
    title: Selector
    link: Selector = Field(default_factory=lambda: Selector(css="a", attr="href"))
    author: Selector | None = None
    status: StatusSelector | None = None
    chapter_count: Selector | None = None
    genres: Selector | None = None
    metrics: dict[str, Selector] = Field(default_factory=dict)  # e.g. {"favorites": {"css": ..., "regex": ...}}
    publisher_id_regex: str | None = None  # applied to the work link, e.g. "novelid=(\\d+)"
    next_page: NextPage | None = None
    max_items: int = Field(200, ge=1, le=2000)

    @field_validator("url")
    @classmethod
    def _url(cls, v):
        if not v.startswith(("https://", "http://")):
            raise ValueError("discovery list url must be absolute http(s)")
        return v

    @field_validator("publisher_id_regex")
    @classmethod
    def _rx(cls, v):
        if v:
            _check_regex(v)
        return v

    @field_validator("metrics")
    @classmethod
    def _metric_names(cls, v):
        for k in v:
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", k):
                raise ValueError(f"metric name {k!r} must be snake_case")
        return v


class DiscoveryRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lists: list[DiscoveryList] = Field(default_factory=list, max_length=20)


class AdapterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _next_link(self):
        if self.chapter_list.mode == "next_link" and self.chapter.next_chapter is None:
            raise ValueError("chapter.next_chapter is required when chapter_list.mode is next_link")
        return self

    schema_version: int = 1
    encoding: str | None = None
    fixture_root: str | None = None  # fixture sources only: directory under backend/fixtures
    blocked_markers: list[str] = Field(default_factory=list)
    conditional_requests: bool = True  # send If-None-Match / If-Modified-Since when re-checking
    force_https: bool = True  # request http:// links of the source over https
    novel: NovelRules
    chapter_list: ChapterListRules
    chapter: ChapterRules
    fixture_tests: list[FixtureTest] = Field(default_factory=list, max_length=20)
    discovery: DiscoveryRules | None = None  # metadata-only listings (milestone D)

    @field_validator("fixture_root")
    @classmethod
    def _fx(cls, v):
        if v and (".." in v or v.startswith("/")):
            raise ValueError("fixture_root must be a relative directory name")
        return v


def validate_config(data: dict) -> AdapterConfig:
    return AdapterConfig.model_validate(data)
