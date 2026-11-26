"""Who made a work in a theme post: the credit in its caption, or a known artist it names.

Theme posts ("Photographers of the Audubon Awards", "Designers of the Russian avant-garde
film posters") gather many makers' works in one post, so the post's subject is no
artist. Their captions usually credit the maker, in a few regular forms:

  "Achilles Tang Photograph by © Brian Skerry"   "Monolithic Gathering © Andy Chisholm"
  "Photo © Adam Parson"                          "Love in the time of Coronavirus" by Salvatore Benintende
  "1924, Books (Please) / A.Rodchenko"           "László Moholy-Nagy A 18" (a known artist named)

Precision comes first: a wrong name is worse than none, so a credit counts only when it
reads as a person's or studio's name, and not a museum, agency or archive. A caption
that is only a known artist's name ("Henri de Toulouse Lautrec") is usually a picture of
them or their studio, not their work, so it credits no one.
"""
import re
import unicodedata

from .parse import looks_like_name, slugify

# Credits that name who holds the picture, not who made it.
NOT_A_MAKER = re.compile(
    r"\b(museum|museo|musée|foundation|fondation|gallery|galerie|estate|archives?|collection|"
    r"library|institute|university|getty|reuters|afp|associated press|ap photo|alamy|"
    r"shutterstock|wikimedia|wikipedia|courtesy|inc|ltd|llc|corp|magazine|news|images|"
    r"pictures|press|agency|studio[s]? ltd|unknown|unattributed|anonymous|police|panda|"
    r"portrait)\b", re.I)

# "© 2019, Peter Fox / Getty", "Photo by © Barbara Willoughby", "Photograph by © Tugo Cheng"
COPYRIGHT_CREDIT = re.compile(r"©\s*(?:\d{4}\s*,?\s*)?(?P<name>[^©/|,;()\n]+?)\s*(?:\d{4})?\s*(?:[/|,;(]|$)")
# "Photo by Gianfranco Gorgoni", "Cover by Nikolai Solonunkin", "“Angels” by Franco Rivolli"
BY_CREDIT = re.compile(r"(?:^|\s|[\"”])by\s+(?P<name>[^©/|,;()\n]+?)\s*$", re.I)
# "1924, Books (Please) / A.Rodchenko" (a slash before a name, at the end)
SLASH_CREDIT = re.compile(r"/\s*(?P<name>[^/|,;()\n]+?)\s*$")


def _clean(name):
    name = re.sub(r"\s+", " ", name).strip(" .-–—:\"“”'’")
    name = re.sub(r"^(?:photo(?:graph)?|cover|image|design|art)\s+(?:by\s+)?", "", name, flags=re.I)
    name = re.sub(r"^CC[\s-]BY(?:-[A-Z]{2})*\s+", "", name)   # a licence: "CC BY-SA Clément Bucco-Lecha"
    return name.strip(" .-–—:")


def _is_maker(name):
    words = name.split()
    return (2 <= len(words) <= 5 and looks_like_name(name) and not NOT_A_MAKER.search(name)
            and not all(w.isupper() and len(w) > 3 for w in words))  # "AMALUNA SHOW"


def credited(caption):
    """The maker a caption credits ('Brian Skerry'), or None."""
    if not caption:
        return None
    caption = unicodedata.normalize("NFC", caption).strip()
    for pattern in (COPYRIGHT_CREDIT, BY_CREDIT, SLASH_CREDIT):
        m = pattern.search(caption)
        if m:
            name = _clean(m.group("name"))
            if _is_maker(name):
                return name
    return None


class ArtistIndex:
    """Finds the archive's artists by full name inside a caption: 'László Moholy-Nagy A 18'
    names laszlo-moholy-nagy. Single-word names (Rembrandt) aren't matched: too many
    collide with ordinary words."""

    def __init__(self, artists):
        """artists: (slug, name) pairs."""
        self.by_tokens = {}
        for slug, name in artists:
            tokens = tuple(slugify(name).split("-"))
            if len(tokens) >= 2:
                self.by_tokens.setdefault(tokens, slug)
        self.lengths = sorted({len(t) for t in self.by_tokens}, reverse=True)

    def named(self, text):
        """(slug, the rest of the text once the name is taken out) for the longest known
        name in text, or None."""
        tokens = slugify(text or "").split("-")
        for n in self.lengths:
            for i in range(len(tokens) - n + 1):
                slug = self.by_tokens.get(tuple(tokens[i:i + n]))
                if slug:
                    rest = tokens[:i] + tokens[i + n:]
                    return slug, [t for t in rest if t]
        return None

    def slug_for(self, name):
        hit = self.named(name)
        return hit[0] if hit and not hit[1] else None


# What can sit beside a name in a caption that is only about the person.
PERSON_WORDS = {"photo", "portrait", "of", "the", "artist", "mr", "mrs", "ms", "dr", "sir",
                "in", "his", "her", "studio", "at", "work", "with", "and", "self", "s", "born",
                "young", "old", "age", "aged", "home", "house"}


def _says_more(rest):
    """Whether the words beside a name say what the work is ('Photogram'), rather than
    only number a picture of the person or their studio ('2', "'s Studio", 'Born in 1923')."""
    return bool({t for t in rest if not t.isdigit()} - PERSON_WORDS)


def strip_credit(title, name):
    """A title without the credit moved into its maker: 'Saba / Anatoly Belsky' -> 'Saba',
    'Obama wizard © Carolyn Kaster' -> 'Obama wizard', 'Herbert Bayer, Universal Bayer
    font' -> 'Universal Bayer font'. A slash left dangling goes too."""
    if not title:
        return title
    if name:
        spelled = r"[\s©:\-]*".join(re.escape(w) for w in re.split(r"[\s-]+", name))
        title = re.sub(r"[\s.,]*(?:\s*(?:/|\bby\b|©|\bphoto(?:graph)?\b|\bcover\b|\bart\b|"
                       r"\billustration\b|\bdesigned\b|\bfrom\b|:))*\s*" + spelled + r"\.?\s*$", "", title, flags=re.I)
        title = re.sub(r"^\s*" + spelled + r"(?:'s)?\s*[,:\-–—]\s*(?=\S)", "", title, flags=re.I)
    return re.sub(r"\s*/\s*$", "", title).strip() or None


def maker(caption, filename_text, index):
    """Who made a theme post's work: ('slug', None) for an artist in the archive,
    (None, 'Name') for a credited maker who isn't, or None."""
    for text in (caption, filename_text):
        name = credited(text)
        if name:
            return (index.slug_for(name), None) if index.slug_for(name) else (None, name)
    if filename_text:   # a letter to sort by: "M Henry Moore Studio"
        filename_text = re.sub(r"^[A-Za-z]\s+(?=\S)", "", filename_text)
    for text in (caption, filename_text):
        hit = index.named(text)
        if hit:   # the name and a title credits them; the name alone is a picture of them
            return (hit[0], None) if _says_more(hit[1]) else None
    return None
