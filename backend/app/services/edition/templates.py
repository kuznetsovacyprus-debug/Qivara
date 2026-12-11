"""Built-in publishing templates. A template is a starting point that each book's design system adapts; the
reading surface (themes, typography floor, navigation) stays the shared Qivara standard."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DesignTemplate

SAFE_THEMES = {  # the shared Qivara reading themes: books tint accents, never these text/background pairs
    "light": {"bg": "#FBFAF7", "text": "#1E1E1E"},
    "dark": {"bg": "#14161A", "text": "#E8E6E1"},
    "parchment": {"bg": "#F3E9D2", "text": "#2B2116"},
    "cinematic": {"bg": "#0B0B0E", "text": "#EDE8DF"},
}
TYPO = {"body_size_px": 18, "line_height": 1.75, "measure_ch": 66, "scale": 1.25}


def _t(key, name, tags, concept, primary, secondary, accent, heading, ornaments, separator, cover, chapter, quote,
       portrait, encyclopedia, illustration):
    return {"key": key, "name": name, "genre_tags": tags, "base": {
        "concept": concept, "palette": {"primary": primary, "secondary": secondary, "accent": accent,
                                        "themes": SAFE_THEMES},
        "typography": {**TYPO, "heading_family": heading, "body_family": "Noto Serif", "zh_family": "Noto Serif SC"},
        "ornaments": ornaments, "separator": separator, "cover_style": cover, "chapter_style": chapter,
        "quote_style": quote, "portrait_style": portrait, "encyclopedia_style": encyclopedia,
        "illustration_style": illustration, "accents": [accent, secondary]}}


BUILTIN = [
    _t("imperial_romance", "Imperial Romance", ["宫廷", "言情", "古言", "romance"], "silk, lanterns and gold leaf",
       "#8E1B2C", "#C9A45C", "#D8B26E", "Cormorant Garamond", "phoenix and peony line ornaments", "gold knot",
       "framed portrait cover, gold foil border", "drop cap with peony corner", "silk ribbon card", "oval cameo",
       "court scroll", "soft painterly, warm light"),
    _t("palace_intrigue", "Palace Intrigue", ["宫斗", "权谋", "intrigue"], "vermilion walls and shadows",
       "#5B1A1A", "#2E2E38", "#B8862B", "Playfair Display", "lattice window fretwork", "seal stamp",
       "dark lacquer cover with seal", "lattice header", "seal-stamped card", "framed half-length",
       "dossier", "chiaroscuro, candlelight"),
    _t("wuxia", "Wuxia", ["武侠", "江湖", "wuxia"], "ink, wind and steel", "#1F2A30", "#7A8B8C", "#A23B2A",
       "EB Garamond", "brush strokes and mountain lines", "brush slash", "ink-wash landscape cover",
       "ink splash header", "brush calligraphy card", "ink silhouette", "jianghu map notes", "ink wash, dynamic motion"),
    _t("xianxia", "Xianxia", ["仙侠", "修仙", "玄幻", "xianxia", "cultivation"], "clouds, jade and starlight",
       "#1E3A5F", "#7FB3B0", "#C8E0D4", "Cinzel", "auspicious clouds", "cloud scroll", "celestial cover, light rays",
       "cloud band header", "jade tablet card", "aura-lit portrait", "cultivation codex", "luminous, ethereal"),
    _t("historical_drama", "Historical Drama", ["历史", "historical"], "archives and lacquer", "#4A3B2A",
       "#8C6E4B", "#B5523B", "Libre Baskerville", "bronze vessel motifs", "bronze ring", "chronicle cover",
       "chronicle header with date line", "archival card", "engraved portrait", "chronicle encyclopedia",
       "realistic period painting"),
    _t("modern_romance", "Modern Romance", ["现言", "都市言情", "modern", "romance"], "city lights and pastel",
       "#C24D6B", "#F2C6C2", "#5A7FA6", "Playfair Display", "minimal line hearts", "dot trio", "photo-like cover",
       "clean header with accent line", "polaroid card", "soft-focus portrait", "profile cards", "soft digital painting"),
    _t("urban_fantasy", "Urban Fantasy", ["都市", "异能", "urban fantasy"], "neon over old streets", "#2B1E4A",
       "#00A6A6", "#F2B134", "Montserrat", "glyph lines", "glowing glyph", "neon cover", "glyph header",
       "neon card", "rim-lit portrait", "case files", "cinematic neon"),
    _t("rebirth", "Rebirth", ["重生", "rebirth"], "a second spring", "#3E5C3A", "#C9D8B6", "#D98E73",
       "Cormorant Garamond", "budding branches", "branch sprig", "split-time cover", "seasonal header",
       "pressed-flower card", "two-time portrait", "then-and-now notes", "luminous watercolor"),
    _t("transmigration", "Transmigration", ["穿越", "穿书", "transmigration"], "two worlds overlapping",
       "#33415C", "#E0B1CB", "#9FD8CB", "Playfair Display", "double-frame motifs", "double ring",
       "mirrored cover", "two-world header", "layered card", "double-exposure portrait", "world compare",
       "layered painterly"),
    _t("mystery", "Mystery", ["悬疑", "推理", "mystery"], "fog, clues and ink", "#2F3A40", "#7D8A8F", "#B23A48",
       "Libre Baskerville", "fingerprint whorls", "evidence pin", "noir cover", "case-file header", "evidence card",
       "shadowed portrait", "casebook", "noir, low key"),
    _t("thriller", "Thriller", ["惊悚", "thriller"], "tension and red lines", "#1A1A1A", "#5C5C5C", "#D7263D",
       "Oswald", "torn edges", "red rule", "high-contrast cover", "bold header", "stamped card", "hard-light portrait",
       "dossier", "high contrast, cinematic"),
    _t("science_fiction", "Science Fiction", ["科幻", "sci-fi", "science fiction"], "stars and circuitry",
       "#0F2A44", "#3FA7D6", "#F5D547", "Exo 2", "circuit traces", "orbit dot", "spacescape cover",
       "HUD header", "terminal card", "hologram portrait", "databank", "concept-art realism"),
    _t("republican_era", "Republican Era", ["民国", "republican"], "1920s Shanghai art deco", "#2C3E50",
       "#B08D57", "#8E3B46", "Poiret One", "art deco fans", "deco diamond", "poster-style cover (no text)",
       "deco header", "gramophone card", "sepia studio portrait", "newspaper archive", "sepia, art deco"),
]


def seed(db: Session) -> int:
    n = 0
    for t in BUILTIN:
        row = db.get(DesignTemplate, t["key"])
        if row is None:
            db.add(DesignTemplate(key=t["key"], name=t["name"], genre_tags=t["genre_tags"], base=t["base"], version=1,
                                  origin="builtin", updated_by="seed"))
            n += 1
    db.flush()
    return n


def all_templates(db: Session) -> list[DesignTemplate]:
    seed(db)
    return db.scalars(select(DesignTemplate).order_by(DesignTemplate.key)).all()


def guess(db: Session, genres: list[str], tags: list[str]) -> str:
    """Template whose genre tags best match the book's (a suggestion; the editor or AI may pick another)."""
    words = " ".join([*(genres or []), *(tags or [])]).lower()
    best, score = "historical_drama", 0
    for t in all_templates(db):
        s = sum(1 for g in t.genre_tags or [] if g.lower() in words)
        if s > score:
            best, score = t.key, s
    return best
