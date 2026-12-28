# The Markdown of camptocamp.org

The texts of the documents (`description`, `summary`, `remarks`, `access`... of their `locales`) are written in
Markdown: the [standard syntax](#standard-markdown), read by [Python-Markdown](https://python-markdown.github.io/), and
the [extensions of camptocamp.org](#camptocamporg-extensions). `title` and a few other fields (`lang`, `version`,
`slope`, `conditions_levels`, `topic_id`, `participants`) are plain values.

The API stores the Markdown as written, and renders it as HTML:

- `GET /{path}/{id}?cook={lang}`: a document, with the HTML of its texts in `cooked`;
- `POST /cooker`: any texts, e.g. for a preview. `{"description": "**bold**"}` answers
  `{"description": "<p><strong>bold</strong></p>"}`.

A text is limited to 400,000 characters (`400` over it).

## Standard Markdown

### Supported

| Element           | Syntax                                                                                    |
| ----------------- | ----------------------------------------------------------------------------------------- |
| Paragraph         | a blank line between two paragraphs                                                       |
| Italic            | `*text*` or `_text_`                                                                      |
| Bold              | `**text**` or `__text__`                                                                  |
| Header            | `# Title` to `###### Title`, or a line underlined with `===` (level 1) or `---` (level 2) |
| Bulleted list     | `* item`, `- item` or `+ item`                                                            |
| Numbered list     | `1. item`                                                                                 |
| Quote             | `> text`, nested with `> > text`                                                          |
| Link              | `[label](https://example.com)`, `[label](https://example.com "title")`                    |
| Link by reference | `[label][ref]`, and `[ref]: https://example.com` alone on a line                          |
| Address, email    | `<https://example.com>`, `<name@example.com>`                                             |
| Inline code       | `` `code` ``                                                                              |
| Code block        | lines indented by 4 spaces, after a blank line                                            |
| Horizontal rule   | `---`, `***` or `___`, after a blank line                                                 |
| Escaped character | `\*`, `\_`, `\#`, `\[`...                                                                 |
| HTML entity       | `&copy;`, `&nbsp;`                                                                        |

Some points differ from what other Markdown parsers do:

- **Line breaks are kept**: a single line break in a paragraph gives a `<br>`.
- **Headers are lowered by one level**: `#` gives `<h2>`, `##` gives `<h3>`..., `#####` and `######` both give `<h6>`
  (`<h1>` is the title of the page). The space after the `#` is optional: a line that starts with a `#` is a
  header, unless it is written `\#`.
- **Headers get an `id`** made from their text (`## Approche d'été` gives `approche-dete`), which links can target:
  `[see the approach](#approche-dete)`. If a title comes again, `_1`, `_2`... is added.
- **A list needs a blank line before it**, and 4 spaces to nest an item (2 are not enough).
- **A numbered list right after a bulleted one** (or the reverse), with only a blank line between them, continues it:
  put a paragraph between the two.

### HTML

Some HTML can be written in the text:

- inline: `a`, `abbr`, `acronym`, `b`, `br`, `code`, `del`, `em`, `i`, `ins`, `s`, `small`, `span`, `strong`, `sub`,
  `sup`;
- blocks: `blockquote`, `center`, `div`, `figure`, `figcaption`, `h1` to `h6`, `hr`, `li`, `ol`, `p`, `pre`, `ul`;
- tables: `table`, `tbody`, `tr`, `th`, `td` (not `thead`).

The output is sanitized: any other tag is shown as text, and the attributes that are not allowed are removed. Few are
allowed: `href` and `title` on `a`, `class` and `style` on `div` (some CSS properties only), `class`, `id` and
`translate` on `span`, `id` on the headers, `colspan` on `td`. Links lead to `http`, `https` and `mailto` addresses, or
to a relative address. Comments are removed.

Markdown is not read inside an HTML block (`<div>`, `<table>`...); it is inside inline tags.

### Not supported

| Syntax                                  | Use instead                                                               |
| --------------------------------------- | ------------------------------------------------------------------------- |
| Images: `![text](address)`, `<img>`     | [`[img=ID]`](#images): only images of camptocamp.org can be shown         |
| Tables with pipes: `\| a \| b \|`       | an HTML `<table>`, or [`L#`](#pitches-l-and-r) for the pitches of a route |
| Fenced code blocks: ```` ``` ````       | a block indented by 4 spaces                                              |
| Strikethrough: `~~text~~`               | `<del>text</del>`                                                         |
| Task lists, footnotes, definition lists | -                                                                         |

An image written `![text](address)` leaves an `<img>` without `src`. The other syntaxes are not interpreted.

## camptocamp.org extensions

In the HTML, the elements made by the extensions carry `c2c:*` attributes, first of all `c2c:role`. They are not valid
links or images by themselves: **a client that shows this HTML has to complete them** (the address of an
internal link, the `src` of an image or an emoji) and to style them.

| Extension | Syntax | `c2c:role` |
| --- | --- | --- |
| [Links to documents](#links-to-documents) | `[[routes/123\|Walker Spur]]` | `internal-link` |
| [Bare addresses](#bare-addresses) | `https://example.com` | - |
| [Images](#images) | `[img=123 right]Caption[/img]` | `embedded-figure`, `embedded-image` |
| [Videos](#videos) | `[video]https://youtu.be/...[/video]` | `video` |
| [Pitches](#pitches-l-and-r) | `L# \| 6a \| 30 m` | `ltag` |
| [Emphasis and id of a header](#headers) | `## Approach # 10 min {#approach}` | `header-emphasis` |
| [Table of contents](#table-of-contents) | `[toc]` | `toc` |
| [Alerts](#alerts) | `!! text`, `!!! text`, `!!!! text` | `info`, `warning`, `danger` |
| [Emojis](#emojis) | `:smile:`, `:hut:` | `emoji` |
| [End of floating images](#end-of-floating-images) | `[p]` | - |
| [Layout blocks](#layout-blocks) | `[cards]`, `[columns]`, `[tabs]`, `[module=x]` | `cards`, `columns`, `tabs`... |
| [Non-breaking spaces](#non-breaking-spaces) | automatic | - |

### Links to documents

```markdown
[[routes/123|Walker Spur]]
[[routes/123#approach|The approach]]
[[routes/123/fr/walker-spur#approach|The approach, in French]]
```

`[[type/id|label]]`, with an optional language, slug (after a language only) and anchor (the `id` of a header):
`[[type/id/lang/slug#anchor|label]]`.

- `type` is `areas`, `articles`, `books`, `images`, `maps`, `outings`, `profiles`, `routes`, `waypoints` or `xreports`.
  The `id` decides: when the document exists, the HTML gives its real type, even if another one was written.
- The label is required; all is in lowercase but the label.
- Prefer it to the full address of the page: the link then opens in the language of the reader.

```html
<a c2c:role="internal-link" c2c:document-type="routes" c2c:document-id="123" c2c:lang="fr"
   c2c:slug="walker-spur" c2c:anchor="approach">The approach, in French</a>
```

There is no `href`: the client builds it, e.g. `https://www.camptocamp.org/routes/123/fr/walker-spur#approach`.

### Bare addresses

```markdown
See https://example.com/topo or www.example.com.
```

An address that starts with `http://`, `https://` or `www.` becomes a link (to `https://` for `www.`). The punctuation
that ends the sentence is left out of it.

Links to other sites, written in any way, get `rel="nofollow ugc"`, except those known to be genuine.

### Images

```markdown
[img=123/]
[img=123 right small/]
[img=123 center big]The *north face* in June[/img]
```

`[img=ID options/]`, or `[img=ID options]caption[/img]`. `ID` is the id of an image document of camptocamp.org. The
caption can hold inline Markdown and links.

| Option                    | Effect                                             | HTML            |
| ------------------------- | -------------------------------------------------- | --------------- |
| `inline` (default)        | position in the text                               | `c2c:position`  |
| `left`, `right`, `center` | on a side, the text flowing around it, or centered | `c2c:position`  |
| (no size)                 | medium size                                        | `c2c:size="MI"` |
| `small`                   | small, square                                      | `c2c:size="SI"` |
| `big`                     | big                                                | `c2c:size="BI"` |
| `orig`                    | the original image                                 | `c2c:size=""`   |

The tag must start its line: in the middle of a sentence, it is shown as text.

```html
<figure c2c:role="embedded-figure" c2c:position="right" c2c:size="SI">
  <img c2c:role="embedded-image" c2c:document-id="123" c2c:size="SI" alt="123" c2c:url="https://..."
       c2c:url-proxy="/images/proxy/123?size=SI" c2c:width="4000" c2c:height="3000">
</figure>
```

There is no `src`: use `c2c:url`, the address of the image, or, when it is missing (unknown image), `c2c:url-proxy`, a
path of the API. `c2c:width` and `c2c:height` are the size of the original, when known. With a caption, the
`<figure>` also holds a `<figcaption>`.

### Videos

```markdown
[video]https://www.youtube.com/watch?v=dQw4w9WgXcQ[/video]

The crux is [in this video](https://vimeo.com/123456?t=1m30s).
```

Videos of **YouTube**, **Vimeo** and **Dailymotion**. `[video]address[/video]` alone on its line is a video on its own
(`c2c:form="embed"`); in a sentence, or for any other link to a video, it is a link (`c2c:form="link"`).

```html
<a href="https://vimeo.com/123456#t=90s" c2c:role="video" c2c:provider="vimeo" c2c:video-id="123456"
   c2c:start="90" c2c:form="link" rel="nofollow ugc">in this video</a>
```

The address is simplified: only the video and its start time (`c2c:start`, in seconds) are kept. The HTML never holds a
player: the client adds it, if it wants one. With another site, the `[video]` tags are shown as text around the link.

### Pitches (`L#` and `R#`)

`L#` numbers the pitches (*longueurs*) of a route, `R#` its belays (*relais*), in a table: one row per line, the cells
separated by `|`.

```markdown
L#= | Grade | Length | Description
L# | 5c | 30 m | The slab
L# | 6a | 25 m | The dihedral
L#~ Walk along the ledge, to the foot of the second tower
L#3-5 | 4 | 100 m | Easy ridge
L# | 6b | 20 m | Harder than L#2
```

gives:

| (empty)                                                             | Grade | Length | Description    |
| ------------------------------------------------------------------- | ----- | ------ | -------------- |
| L1                                                                  | 5c    | 30 m   | The slab       |
| L2                                                                  | 6a    | 25 m   | The dihedral   |
| Walk along the ledge, to the foot of the second tower (whole width) |       |        |                |
| L3-5                                                                | 4     | 100 m  | Easy ridge     |
| L6                                                                  | 6b    | 20 m   | Harder than L2 |

| At the start of a line  | Row                                    |
| ----------------------- | -------------------------------------- |
| `L#`                    | the next number                        |
| `L#12`                  | this number; the next `L#` is 13       |
| `L#3-5`                 | several pitches; the next `L#` is 6    |
| `L#12bis`, `L#12bis-14` | a number with a label                  |
| `L#=`                   | a header row                           |
| `L#~ text`              | a text on the whole width of the table |

- `L` and `R` are counted apart, and the count goes on through the whole text, from one table to the next.
- In another cell, `L#2` is written L2, and `L#` alone gives the number of the row. Outside of these tables, `L#` is
  plain text.
- The first cell holds the tag only: `L# | 6a`, not `L# : 6a`.
- Labels (`L#12bis`) cannot be mixed with automatic numbers (`L#`) in a text.
- A tag that cannot be numbered is shown as `<code>L#</code>`, and so are all those after it.
- A row goes on with the lines below it, up to the next tag or a blank line. A `|` always ends a cell, even written
  `\|`, except in a `[[type/id|label]]` link.
- The numbers are only computed at the top level of the text: in an alert, a quote or a layout block, the table keeps
  `L#` as written.

The HTML is a `<table c2c:role="ltag">`, where each number is
`<span class="pitch"><span translate="">L</span>1</span>`.

### Headers

```markdown
## Approach # 10 min
## Descent {#descent}
## Gear # for two {#gear}
```

- A second `#` starts an emphasis, less visible than the title:
  `<h3 id="approach">Approach<span c2c:role="header-emphasis"> 10&nbsp;min</span></h3>`. It is left out of the `id` and
  of the table of contents. A title cannot therefore hold a `#`, even written `\#`.
- `{#id}` at the end of the line sets the `id` of the header (letters, digits, `-` and `_`), so that the links to it
  still work when its title changes. Use lowercase letters: the anchor of a `[[type/id#anchor|label]]` has no others.

### Table of contents

```markdown
[toc]
```

Alone in its paragraph, it is replaced by the list of the headers of the text, from `#` to `###`, in a
`<div c2c:role="toc">`.

### Alerts

```markdown
!! For information

!!! A warning
!!! on two lines

!!!! A danger
```

A `<div>` with the `c2c:role` `info` (`!!`), `warning` (`!!!`) or `danger` (`!!!!`). Each line of the alert starts with
the marks. It can hold paragraphs, lists, headers and images: separate them with a line holding the marks only. Headers
and images must directly follow the marks, with no space: `!!![img=123/]`, `!!!## Title`.

### Emojis

```markdown
:smile: :snowflake: :hut: :skitouring:
```

- The names of [EmojiOne](https://github.com/joypixels/emojione) (version 1), e.g. `:smile:`, `:+1:`.
- The icons of the waypoints: `:access:`, `:base_camp:`, `:bergschrund:`, `:bisse:`, `:bivouac:`, `:camp_site:`,
  `:canyon:`, `:cave:`, `:cliff:`, `:climbing_indoor:`, `:climbing_outdoor:`, `:confluence:`, `:gite:`, `:glacier:`,
  `:hut:`, `:lake:`, `:local_product:`, `:locality:`, `:misc:`, `:paragliding_landing:`, `:paragliding_takeoff:`,
  `:pass:`, `:pit:`, `:shelter:`, `:slackline_spot:`, `:summit:`, `:virtual:`, `:waterfall:`, `:waterpoint:`,
  `:waypoints:`, `:weather_station:`, `:webcam:`.
- The icons of the activities: `:hiking:`, `:ice_climbing:`, `:mountain_biking:`, `:mountain_climbing:`,
  `:paragliding:`, `:rock_climbing:`, `:skitouring:`, `:slacklining:`, `:snow_ice_mixed:`, `:snowshoeing:`,
  `:via_ferrata:`.

An unknown name is shown as it is written; `\:smile:` shows `:smile:`.

```html
<img c2c:role="emoji" c2c:emoji-db="c2c-waypoints" c2c:svg-name="hut" alt=":hut:">
```

There is no `src`: the client chooses its image from `c2c:emoji-db` (`emojione`, `c2c-waypoints` or `c2c-activities`)
and `c2c:svg-name` (for `emojione`, the Unicode code point: `1f604`), or shows the `alt`, which is the emoji itself when
it has a Unicode character.

### End of floating images

```markdown
[img=123 right/]
A text beside the image.

[p]

A text below the image.
```

`[p]`, alone on its line, puts what follows below the images on the left or on the right
(`<div style="clear:both"></div>`).

### Layout blocks

To lay out a page such as a portal. Each marker is alone on its line. The blocks can be nested, and a block that is not
closed ends with the text.

They are recent: the camptocamp.org interface does not lay them out yet.

Leave a blank line after `[cards]`, `[columns]` or `[tabs]` when the block holds a header, an image, a video or an `L#`
table: without it, they end the block, and its other markers are shown as text.

**Cards**: one per line, a link and its description.

```markdown
[cards]
[The forum](https://forum.camptocamp.org) to ask a question
[[articles/123|Our guide]] to prepare an outing
[/cards]
```

**Columns**, side by side:

```markdown
[columns]
The first column
[column]
The second column
[/columns]
```

**Tabs**, with a label of 60 characters at most. A text before the first tab is shown before the tabs.

```markdown
[tabs]
[tab=Day outings]
The text of the first tab
[tab=Trips]
The text of the second tab
[/tabs]
```

**Modules**: a part of the page computed by the client, with its options. The API does not check the name: a
client shows nothing for a module that it does not know.

```markdown
[module=outings count=3]
```

| Block   | HTML                                                                                   |
| ------- | -------------------------------------------------------------------------------------- |
| Cards   | `<div c2c:role="cards">`, with a paragraph where each line is a card                   |
| Columns | `<div c2c:role="columns">`, with a `<div c2c:role="column">` per column                |
| Tabs    | `<div c2c:role="tabs">`, with a `<div c2c:role="tab" c2c:label="Day outings">` per tab |
| Module  | `<div c2c:role="module" c2c:module="outings" c2c:options="count=3"></div>`             |

### Non-breaking spaces

Added automatically where a line must not be cut, but not in code:

- between a digit and a lowercase letter (`1200 m`, `3 h`), and before a colon (`Note : ...`);
- a narrow one before `;`, `?` and `!`, after a letter or a digit.

## For developers

- Each extension is a module of this folder, registered in [`__init__.py`](__init__.py). Its tests are pairs of `.md` and
  `.html` files in [`tests/markdown`](../tests/markdown). Update this page with the syntax.
- The output is cleaned from any XSS injection with [nh3](https://github.com/messense/nh3): the tags and attributes
  allowed are in `_get_cleaner()`.
- The parser has been tested and fuzzed (about 100,000,000 tests), which found issues in Python-Markdown
  ([1](https://github.com/Python-Markdown/markdown/issues/643),
  [2](https://github.com/Python-Markdown/markdown/issues/640),
  [3](https://github.com/Python-Markdown/markdown/issues/639)) and in
  [Bleach](https://github.com/mozilla/bleach/issues/352), the former sanitizer.
