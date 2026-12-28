"""Check fixed initial comment coverage and explicit record ownership."""
from __future__ import annotations

import re

import soupsieve

from .article_text import (author_key, article_html, is_article_html,
                           article_markdown, TIMESTAMP_LINE, mask_markdown_code, mask_markdown_inline_code, label_key,
                           validate_labels, declared_labels, article_field_text)
from .body_coverage import tokens
from .dynamic_lists import visible_html_text
from .reference_quality import markdown_links, visible_markdown_links, without_markdown_images


def validate_comment_contract(contract):
    """Validate the current fixed comment coverage contract."""
    if not isinstance(contract, dict) or type(contract.get("version")) is not int or contract["version"] != 2:
        raise ValueError("only fixed comment coverage version 2 is supported")
    allowed = {'version', 'minimum_comments', 'record_selector', 'author_selector',
               'body_selector', 'section_markers', 'id_attribute', 'text_scope',
               'ignored_labels', 'unavailable_notices'}
    if set(contract) - allowed or type(contract.get('minimum_comments')) is not int or contract['minimum_comments'] < 1:
        raise ValueError('comment coverage requires a positive minimum')
    validate_labels(contract)
    scope = contract.get('text_scope')
    if scope is not None:
        if (not isinstance(scope, dict) or set(scope) != {'body_end', 'end_markers'}
                or not isinstance(scope['body_end'], str) or not tokens(scope['body_end'])
                or not isinstance(scope['end_markers'], list)
                or any(not isinstance(marker, str) or not tokens(marker) for marker in scope['end_markers'])):
            raise ValueError('invalid comment text scope')
    elif 'text_scope' in contract:
        raise ValueError('invalid comment text scope')
    try:
        for key in ('record_selector', 'author_selector', 'body_selector'):
            if not isinstance(contract[key], str) or not contract[key].strip():
                raise ValueError('empty comment selector')
            soupsieve.compile(contract[key])
        if 'id_attribute' in contract and not re.fullmatch(r'[a-zA-Z_][\w:-]*', contract['id_attribute']):
            raise ValueError('invalid comment ID attribute')
        markers = contract['section_markers']
        if not isinstance(markers, list) or not markers or any(not isinstance(x, str) or not x.strip() for x in markers):
            raise ValueError('comment section markers required')
    except (KeyError, TypeError, re.error, soupsieve.SelectorSyntaxError) as error:
        raise ValueError('invalid comment contract') from error


def _html_records(content, contract):
    soup = article_html(content)
    cards = soup.select(contract['record_selector'])
    rows = []
    for card in cards:
        def owner(node):
            return node.find_parent(lambda x: soupsieve.match(contract['record_selector'], x))
        fields = [[node for node in card.select(contract[key]) if owner(node) is card]
                  for key in ('author_selector', 'body_selector')]
        parent = card.find_parent(lambda x: soupsieve.match(
            contract.get('parent_record_selector', contract['record_selector']), x))
        parent_index = next((i for i, candidate in enumerate(cards) if candidate is parent),
                            -1 if parent is not None else None)
        source_id = card.get(contract.get('id_attribute', 'id'))
        if isinstance(source_id, list):
            source_id = ' '.join(sorted(set(source_id)))
        row = {'parent': parent_index, 'source_id': source_id}
        if any(len(nodes) != 1 for nodes in fields):
            rows.append(row)
            continue
        author, body = [nodes[0] for nodes in fields]
        copy = article_html(str(body))
        for nested in list(copy.select(contract['record_selector'])):
            if nested.parent is not None:
                nested.decompose()
        row.update(author=visible_html_text(str(author)), text=visible_html_text(str(copy)))
        rows.append(row)
    return rows


def _section_marker_tokens(line, *, representation=None):
    """Ignore changing count decorations only on a comment section heading."""
    label = re.sub(r'^\s*#{1,6}\s+', '', line).strip().rstrip(':：')
    label = re.sub(r'^[0-9]+(?:\s*(?:条|则|件)\s*|\s+)', '', label)
    label = re.sub(r'\s*(?:\(\s*[0-9]+\s*(?:条|则|件)?\s*\)|（\s*[0-9]+\s*(?:条|则|件)?\s*）)\s*$', '', label)
    return tuple(tokens(label, representation=representation))


# These are interface controls, not author identities or comment bodies. Match
# whole labels only: a real comment can discuss logging in or loading a page.


def valid_comment_records(rows, contract, *, representation=None):
    controls = declared_labels(contract, 'ignored_labels')
    unavailable = declared_labels(contract, 'unavailable_notices')
    valid, seen = [], set()
    for row in rows:
        author, body = row.get('author'), row.get('text')
        if (author_key(author, representation=representation) is None or not isinstance(body, str)
                or author_key(body, representation=representation) is None
                or label_key(author, representation=representation) in controls
                or label_key(body, representation=representation) in controls
                or label_key(body, representation=representation) in unavailable):
            continue
        # Preserve separately identified equal comments. Without source IDs,
        # repeated identical records provide no evidence of additional coverage.
        identity = ('id', row.get('source_id') or row.get('id')) if row.get('source_id') or row.get('id') else (
            'text', author_key(author, representation=representation), label_key(body, representation=representation))
        if identity not in seen:
            seen.add(identity)
            valid.append(row)
    return valid


def _comment_time_metadata(line, *, representation=None):
    """Recognize standalone serializer timestamps, not date mentions in prose.

    Plain output consisting only of an author and date cannot distinguish a
    timestamp from a date-only comment. Native HTML body ownership remains the
    unambiguous representation for that unusual case.
    """
    stamp = (line if representation == 'plain_text' else visible_markdown_links(line)).strip()
    # Serialized comment footers may append permalink and quote controls.
    # Match the whole footer so date mentions in real prose remain content.
    stamp = re.sub(r'(?:\s*\|\s*(?:#|引用|Reply|Quote))*\s*$', '', stamp, flags=re.I)
    return bool(TIMESTAMP_LINE.fullmatch(stamp) or re.fullmatch(
        r'\d{4}年\s*\d{1,2}月\s*\d{1,2}日\s+\d{1,2}:\d{2}(?::\d{2})?', stamp))


def _coverage_text_start(lines, contract, *, representation=None, html_fallback=False):
    """Prefer the reviewed body ending over an earlier navigation label.

    The ending is a scope hint, not an additional exact-body pass requirement.
    If it is absent, an explicit comment heading can independently establish
    the component. A bare navigation label cannot do so for scoped contracts.
    """
    marker_tokens = lambda value: _section_marker_tokens(value, representation=representation)
    markers = {_section_marker_tokens(x) for x in contract['section_markers']}
    scope = contract.get('text_scope')
    end_markers = {_section_marker_tokens(x) for x in scope['end_markers']} if scope else set()
    first = 0
    found_ending = False
    if scope:
        expected = ' '.join(tokens(visible_markdown_links(scope['body_end'])))
        fragments, owners = [], []
        for index, line in enumerate(lines):
            normalized = ' '.join(tokens(line if representation == 'plain_text' else visible_markdown_links(line),
                                        representation=representation))
            if not normalized:
                continue
            fragments.append(normalized)
            owners.extend([index] * (len(normalized) + 1))
        # Frozen endings are character slices, so their first or last word
        # may be partial. Match normalized text, not whole-token sequences.
        # Retain character ownership to find the actual ending line even when
        # a serializer wraps the same visible prose onto multiple lines.
        normalized_content = ' '.join(fragments)
        offset = normalized_content.find(expected)
        if offset >= 0:
            # A real section heading disambiguates earlier body repetitions
            # without allowing a later comment quoting the ending to move the
            # start boundary past already displayed comments.
            section = next((index for index, line in enumerate(lines)
                            if index > owners[offset + len(expected) - 1]
                            and re.match(r'\s*#{1,6}\s+', line)
                            and marker_tokens(line) in markers), None)
            if section is not None:
                candidate = normalized_content.find(expected, offset + 1)
                while candidate >= 0 and owners[candidate + len(expected) - 1] < section:
                    offset = candidate
                    candidate = normalized_content.find(expected, candidate + 1)
        if offset >= 0:
            first = owners[offset + len(expected) - 1] + 1
            found_ending = True
    for index in range(first, len(lines)):
        # A reviewed end boundary wins over a historical start label. Forms
        # below the last comment must never open a new discussion component.
        if marker_tokens(lines[index]) in end_markers:
            break
        # A standalone label with a discussion count is stronger evidence
        # than a bare navigation label. Never infer a section from a link.
        label = lines[index].strip()
        if representation != 'plain_text' and label.startswith('**') and label.endswith('**'):
            label = label[2:-2].strip()
        if representation != 'plain_text':
            label = re.sub(r'^#{1,6}\s+', '', label)
        count = re.fullmatch(r'(.+?)\s+\d+|\d+\s+(.+)', label) if '[' not in label else None
        counted = count and marker_tokens(count[1] or count[2]) in markers
        if not counted and marker_tokens(lines[index]) not in markers:
            continue
        heading = None if representation == 'plain_text' else re.match(r'\s*(#{1,6})\s+', lines[index])
        if not scope or found_ending or heading or counted:
            # The article may have related links before a real thread heading.
            # A bare control below earlier records cannot reset the thread.
            if found_ending and not (heading or counted) and any(line.strip() for line in lines[first:index]):
                break
            return index + 1, len(heading[1]) if heading else 0, bool(heading or counted) or representation == 'plain_text'
    # Flattened HTML can turn credits, tags and share controls into author/body pairs.
    # Without native records, require evidence of the discussion section itself.
    return (first, 0, True) if found_ending and not html_fallback else (None, 0, False)


def _text_author(stripped, heading, heading_authors, explicit_scope, new_paragraph, *, representation=None):
    """Recognize one author format without treating inline prose as a new record."""
    if heading:
        return heading[2], '', True, 'structural'
    links = [] if representation == 'plain_text' else [link for link in markdown_links(stripped) if not link.is_image]
    if len(links) == 1 and links[0].start == 0:
        suffix = stripped[links[0].end:].strip()
        if explicit_scope and re.fullmatch(
                r'[:：]|(?:\d{4}-)?\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?(?:\s*·\s*[^·]+)?', suffix):
            return links[0].label, '', False, 'structural'
        if not heading_authors and not suffix:
            return links[0].label, '', False, 'structural'
    if heading_authors:
        return None, '', True, None
    if explicit_scope and representation != 'plain_text':
        stripped = re.sub(r'^\d{1,9}[.)]\s+(?=\*\*)', '', stripped)
    bold = None if representation == 'plain_text' else re.fullmatch(r'\*\*(.+?)\*\*[:：]?', stripped)
    if bold:
        return bold[1], '', False, 'structural'
    delimiter = r'(?::(?=\s|$)|：)' if representation == 'plain_text' else r'[:：]'
    colon = re.fullmatch(r'([^\n:：]{1,120})' + delimiter + r'\s*(.*)', stripped)
    if explicit_scope and colon and not colon[2].startswith('//'):
        if new_paragraph:
            return colon[1], colon[2], False, 'colon'
        if not colon[2]:
            return colon[1], '', False, 'colon'
    return None, '', False, None


def _dated_replies(lines, controls, end_markers, markers, rows):
    """Read standalone authors with repeated date headers or footers."""
    visible = []
    paragraphs = set()
    for line in lines:
        if _section_marker_tokens(line, representation='plain_text') in end_markers:
            break
        if not line.strip():
            paragraphs.add(len(visible))
        elif label_key(line, representation='plain_text') not in controls:
            visible.append(line.strip())
    # A body ending may precede publication metadata and then the actual
    # discussion heading. Only the discussion can declare an author.
    section = 0
    for i, label in enumerate(visible):
        heading = re.sub(r'^(?:\d+\s+)|(?:\s+\(?\d+\)?)$', '', label)
        if _section_marker_tokens(heading, representation='plain_text') in markers:
            section = i + 1
            break
    visible = visible[section:]
    footers = {}
    headers = []
    for i, line in enumerate(visible):
        if re.fullmatch(r'[A-Za-z]{3,9} \d{1,2}(?:st|nd|rd|th)?, \d{4} at \d{1,2}:\d{2}', line):
            footers[i] = i + 1
        elif re.fullmatch(r'\d{4}-\d{2}-\d{2}', line) and i + 1 < len(visible) and visible[i+1].isdecimal():
            footers[i] = i + 2
        elif i and re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}:\d{2}', line):
            headers.append((i - 1, i + 1))
        elif i >= 2 and visible[i-1] == '•' and re.fullmatch(r"[A-Za-z]{3} \d{1,2} ['’]\d{2}", line):
            headers.append((i - 2, i + 1))
    # Explicit paragraph attribution ends the dated sequence. Later
    # timestamps in that author's prose do not establish new authors.
    explicit = []
    if headers or footers:
        for i, line in enumerate(visible):
            match = re.fullmatch(r'([^:：]{1,80})(?::(?:\s+|$)|：)(.*)', line)
            if match and headers and i < headers[0][0]:
                return []
            if footers and not headers and i < max(footers.values()):
                continue
            if (match and (i + section in paragraphs or not match[2])
                    and not re.fullmatch(r'notes?|details?|warnings?|examples?|updates?|edit|ps|p\.s\.',
                                         match[1], re.I)):
                tail = next((pos for pos, row in enumerate(rows) if row['author'] == match[1].strip()), None)
                if tail is None:
                    continue
                headers = [(author, start) for author, start in headers if start <= i]
                footers = {end: after for end, after in footers.items() if after <= i}
                if not (headers or footers):
                    return []
                explicit = rows[tail:]
                visible = visible[:i]
                break
    blocks = []
    if len(headers) >= 2 or (headers and explicit):
        for index, (author, start) in enumerate(headers):
            end = headers[index+1][0] if index+1 < len(headers) else len(visible)
            blocks.append([visible[author], *visible[start:end]])
    elif len(footers) >= 2 or (footers and explicit):
        start = 0
        for end, following in footers.items():
            blocks.append(visible[start:end])
            start = following
    if any(block and re.match(r'^[^:：]{1,80}(?::(?:\s|$)|：)', block[0]) for block in blocks):
        return []
    return [{'author': block[0], 'text': '\n'.join(block[1:])}
            for block in blocks if len(block) >= 2 and len(block[0]) <= 80
            and not re.search(r':(?:\s|$)|：', block[0])] + explicit


def _coverage_text_records(content, contract, *, representation=None, html_fallback=False):
    """Read explicit author/body formatting without a frozen author list.

    An unlabelled prose block cannot establish author attribution. Subheadings,
    linked/bold author lines and colon-labelled records are supported; ambiguous
    bare names are deliberately not guessed from arbitrary prose. Colon-style
    authors additionally require a section heading or reviewed body ending: a
    plain navigation label must not turn article captions into authors.
    Author headings are peers; deeper headings remain in the current comment.
    """
    # Code may be comment text, but cannot introduce fake record boundaries.
    literal = representation == 'plain_text'
    visible = (lambda value: value) if literal else visible_markdown_links
    if literal:
        fences, restore_inline_code = {}, lambda value: value
    else:
        # Rejoin split list markers and bold author labels only for
        # serialized comment blocks, leaving the quoted body untouched.
        content = re.sub(r'(?m)^ {0,3}(\d+[.)]) \*\*[ \t]*\n[ \t]+([^\n*]+)\n[ \t]+\*\*(?=\s*\n[ \t]*>)',
                         r'\1 **\2**', content)
        content = re.sub(r'(?m)^ {0,3}(\d+[.)])[ \t]*\n(?=Pingback: )', r'\1 ', content)
        content = re.sub(r'(?m)^ {1,3}(?=\d+[.)]\s+Pingback: \[)', '', content)
        # A nested ordered reply is list content. Keep the quoted text
        # opaque, exposing only reply authors under a numbered parent.
        content = re.sub(
            r'(?m)(^ {0,3}\d{1,9}\. \*\*[^\n]+\*\*[ \t]*\n(?:[ \t]*\n| {4,}\S[^\n]*(?:\n|$))+)',
            lambda block: re.sub(r'(?m)^ {4,}(?=\d{1,9}\. \*\*[^\n]+\*\*[ \t]*\n[ \t]*\n +> )',
                                 '', block[0]), content)
        content, fences = mask_markdown_code(content, retain=True)
        content, restore_inline_code = mask_markdown_inline_code(content, fences.values())
    prefix = '\ue000coverage-paragraph'
    while prefix in content:
        prefix += '_'
    if not literal:
        content = without_markdown_images(content)
    paragraph_marker = prefix + 'paragraph'
    content = re.sub(r'\n[ \t]*\n', '\n' + paragraph_marker + '\n', content)
    if not literal:
        content = visible_html_text(str(article_html(content)), preserve_source_whitespace=True, preserve_links=True)
    lines = content.replace(paragraph_marker, '').splitlines()
    markers = {_section_marker_tokens(x) for x in contract['section_markers']}
    start, section_level, explicit_scope = _coverage_text_start(
        lines, contract, representation=representation, html_fallback=html_fallback)
    if start is None:
        return []
    end_markers = {_section_marker_tokens(x) for x in contract.get('text_scope', {}).get('end_markers', [])}
    controls = declared_labels(contract, "ignored_labels")
    rows, current = [], None
    heading_authors = False
    author_heading_level = None
    standalone_colon_authors = None
    speech_attribution_authors = False
    # A linked timestamp identifies the record. Collapse the adjacent profile
    # (which may include a joined date) before assigning text to authors.
    permalink_authors = {}
    timestamps = set()
    if explicit_scope and not literal:
        previous = start
        for pos in range(start, len(lines)):
            if not re.fullmatch(
                    r"[•*-]?\s*\[[A-Za-z]{3} \d{1,2} ['’]?\d{2,4}(?:\s*•[^\]]+)?\]"
                    r"\(https?://[^\s)]+#comment-[\w-]+\)", lines[pos].strip()):
                continue
            timestamps.add(pos)
            candidates = [j for j in range(previous, pos) if lines[j].strip()]
            if not candidates:
                continue
            index = candidates[-1]
            # Expanded profiles repeat the display name as a link before
            # the biography and join date. A photo inside a reply cannot
            # establish this boundary.
            if re.fullmatch(r'[A-Za-z]{3} \d{1,2}, \d{4}', lines[index].strip()):
                for j in range(len(candidates) - 2, 0, -1):
                    link = lines[candidates[j]].strip()
                    prior = lines[candidates[j - 1]].strip()
                    if link.startswith('[') and visible(link).strip() == prior:
                        index = candidates[j - 1]
                        break
                else:
                    continue
            name = lines[index].strip()
            # Multiple words in prose are not an author signature. Require
            # structural evidence for a display name beyond a single handle.
            prior_index = candidates.index(index)
            avatar = prior_index and lines[candidates[prior_index - 1]].strip().startswith('[](')
            contiguous_handle = (index == pos - 1 or index == candidates[0]) and re.fullmatch(r'@?[\w-]+', name)
            if (avatar or contiguous_handle) and name not in fences:
                permalink_authors[index] = (name, pos, bool(avatar))
            previous = pos + 1
    profile_end = -1
    suspended = False
    for offset, line in enumerate(lines[start:], start):
        previous_blank = offset == start or not lines[offset - 1].strip()
        stripped = line.strip()
        if stripped in fences:
            if current is not None:
                    current['text'] += '\n' + stripped
            continue
        marker = _section_marker_tokens(line, representation=representation)
        # A declared closing notice can be followed by a sign-in link.
        if not literal and end_markers and '[' in line:
            links = markdown_links(line)
            if links and _section_marker_tokens(line[:links[0].start]) in end_markers:
                break
        if marker in end_markers:
            # Pagination can flank a list. Only skip a repeated leading
            # boundary when it introduces a numbered pingback list.
            following = [s.strip() for s in lines[offset + 1:] if s.strip()][:2]
            if (not rows and explicit_scope and len(following) == 2
                    and ((literal and re.fullmatch(r'(Older|Newer) comments', following[0], re.I)
                          and following[1].startswith('Pingback: '))
                         or (not literal and re.fullmatch(r'\[[^]]+\]\([^)]+\)', following[0])
                             and re.match(r'1[.)]\s+Pingback:\s+', following[1])))
                    and any(_section_marker_tokens(s, representation=representation) == marker
                            for s in lines[offset + 1:])):
                continue
            break
        heading = None if literal else re.fullmatch(r'\s*(#{1,6})\s+(.+?)\s*', line)
        if heading and section_level and len(heading[1]) <= section_level:
            if len(heading[1]) < section_level:
                break
            current = None
            suspended = marker not in markers
        if suspended:
            continue
        if offset in permalink_authors:
            name, stamp, explicit = permalink_authors[offset]
            # A bare handle inside a heading-based reply needs a body after
            # the timestamp. At a section boundary it belongs to the reply.
            begins_reply = explicit or current is None or profile_end >= 0
            if not begins_reply and current['text'].strip():
                following = next((s.strip() for s in lines[stamp + 1:] if s.strip()), '')
                begins_reply = (following and not re.match(r'#{1,6}\s|\*\*[^*]+\*\*$', following)
                                and _section_marker_tokens(following, representation=representation)
                                not in end_markers)
            if begins_reply:
                profile_end = stamp
                current = {'author': name, 'text': ''}
                rows.append(current)
                continue
        if offset <= profile_end or offset in timestamps:
            continue
        # A heading opening an otherwise empty reply belongs to its body.
        # Once prose exists, allow the first heading-based author to start.
        opening_heading = (author_heading_level is None and profile_end >= 0
                           and current is not None and not current['text'].strip())
        if heading and (opening_heading or (author_heading_level is not None
                                           and len(heading[1]) > author_heading_level)):
            if current is not None:
                current['text'] += '\n' + visible(line)
            continue
        if label_key(visible(stripped), representation=representation) in controls:
            current = None
            continue
        if _section_marker_tokens(line, representation=representation) in markers:
            if not rows and heading:
                # Metadata may separate the reviewed ending from the section
                # heading. Retain its level before reading any author records.
                section_level = len(heading[1])
                explicit_scope = True
            current = None
            continue
        prefix = '' if literal else r'(?:\d+[.)]\s+)?'
        pingback = re.fullmatch(r'\s*' + prefix + r'Pingback:\s+(.+?)\s*', line)
        if pingback:
            label = visible(pingback[1])
            rows.append({'author': label, 'text': visible(line).strip()})
            current = None
            continue
        if _comment_time_metadata(line, representation=representation):
            continue
        # A serializer may escape only the opening bracket in a display
        # name. Repair it only when a preceding avatar links to the same URL.
        if not literal and stripped.startswith('[*') and r'\[' in stripped:
            previous_line = next((s.strip() for s in reversed(lines[start:offset]) if s.strip()), '')
            if (previous_line.startswith('[](') and '](' in stripped
                    and previous_line.endswith('](' + stripped.rsplit('](', 1)[1])):
                stripped = re.sub(r'\\\[([^\[\]\\]+)\](?=\*\]\()', r'\\[\1\\]', stripped)
        author, body, heading_authors, author_format = _text_author(
            stripped, heading, heading_authors, explicit_scope,
            current is None or previous_blank, representation=representation)
        # A sentence introducing a linked URL and that URL belong to
        # the same reply. A standalone linked name still starts a record.
        if profile_end >= 0 and current is not None and author is not None:
            following = next((s.strip() for s in lines[offset + 1:] if s.strip()), '')
            if (not author.strip() or (author_format == 'colon' and not body and markdown_links(following))
                    or (stripped.startswith('[') and current['text'].rstrip().endswith((':', '：')))):
                author = None
        # Once the serializer establishes standalone "Author:" lines, inline
        # colon paragraphs belong to that author's body, not another record.
        if standalone_colon_authors and body:
            author = None
        if speech_attribution_authors and author_format == 'colon' and author is not None and not re.fullmatch(r'.+\s+说', author):
            author = None
        if author is not None:
            profile_end = -1
            if standalone_colon_authors is None:
                standalone_colon_authors = bool(re.fullmatch(r'[^\n:：]+[:：]', stripped))
                # Explicit "name says:" serialization distinguishes author
                # lines from colon-ended explanations and quoted addressees.
                speech_attribution_authors = standalone_colon_authors and bool(re.fullmatch(r'.+\s+说', author))
            if heading:
                author_heading_level = len(heading[1])
            current = {'author': visible(author), 'text': visible(body)}
            rows.append(current)
        elif current is not None:
            current['text'] += '\n' + visible(line)
    for row in rows:
        if not literal and re.fullmatch(r'[>\s]+', row['text']):
            row['text'] = ''
        row['author'] = article_field_text(row['author'], restore_inline_code, representation=representation)
        row['text'] = article_field_text(row['text'], restore_inline_code, representation=representation,
                                         literal_blocks=fences)
    dated = []
    if literal and explicit_scope:
        for row in rows:
            if re.fullmatch(r'\s*\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}:\d{2}\s*', row['text']):
                row['text'] = ''
        dated = _dated_replies(lines[start:], controls, end_markers, markers, rows)
    if dated and len(valid_comment_records(dated, contract, representation=representation)) > len(
            valid_comment_records(rows, contract, representation=representation)):
        return dated
    return rows


def _verify_comment_coverage(content, contract, *, representation=None):
    if is_article_html(content, representation=representation):
        native = article_html(content).select(contract['record_selector'])
        rows = (_html_records(content, contract) if native
                else _coverage_text_records(article_markdown(content, representation=representation),
                                            contract, html_fallback=True))
    else:
        rows = _coverage_text_records(content, contract, representation=representation)
    valid = valid_comment_records(rows, contract, representation='plain_text')
    return {'article_comments_mode': 'fixed_coverage',
            'article_comments_pass': len(valid) >= contract['minimum_comments'],
            'article_comment_count': len(valid),
            'article_comment_minimum': contract['minimum_comments']}


def verify_article_comments(content, contract, *, representation=None):
    """Check fixed visible-comment coverage without a runtime reference."""
    validate_comment_contract(contract)
    return _verify_comment_coverage(content, contract, representation=representation)
