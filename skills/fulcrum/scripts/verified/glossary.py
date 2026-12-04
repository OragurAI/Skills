"""Evidence-linked glossary preparation; supervisor supplies semantic judgments."""
import copy
from .policy import approved, fingerprint, number, require, validate_items


def materials(value, path=''):
    """JSON pointer locators bind excerpts to immutable intake material."""
    rows = {}
    if isinstance(value, dict):
        for key, child in value.items():
            escaped = str(key).replace('~', '~0').replace('/', '~1')
            rows.update(materials(child, path + '/' + escaped))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            rows.update(materials(child, path + '/' + str(index)))
    elif isinstance(value, str) and value.strip():
        rows[path] = value
    return rows


def draft(intake, candidates=None):
    sources = materials({'metadata': intake['metadata'], 'user_context': intake['user_context']})
    return dict(source_sha256=intake['source_sha256'], intake_sha256=fingerprint(intake),
                glossary_version=2, complete=False, reviewer='', empty_reason='',
                materials=sources, items=candidates or [])


def select(items, config, checks, intake, target='local'):
    """Validate independent relevance and spelling evidence before prompt admission."""
    validate_items(items)
    sources = materials({'metadata': intake['metadata'], 'user_context': intake['user_context']})
    admitted, excluded = [], []
    for original in items:
        if original.get('kind') != 'term':
            continue
        item = copy.deepcopy(original)
        if not approved(item, config, checks):
            excluded.append(dict(id=item['id'], reason='unapproved_or_uncertain'))
            continue
        require(bool(item.get('relevance_reason', '').strip()), 'Explain relevance to this recording')
        relevance = item.get('relevance', [])
        require(isinstance(relevance, list), 'Relevance citations must be a list')
        cited = any(isinstance(e.get('quote'), str) and bool(e['quote'].strip())
                    and e.get('path') in sources and e['quote'] in sources[e['path']]
                    for e in relevance)
        if not cited:
            excluded.append(dict(id=item['id'], reason='missing_intake_relevance_citation'))
            continue
        require(item.get('conflicting_variants', []) == [] or
                bool(item.get('conflict_resolution', '').strip()), 'Explain conflicting variants')
        # Ratings remain supervisor judgments and are never acoustic confidence.
        for name in ('relevance_score', 'confusion_risk', 'evidence_quality'):
            number(item.get(name), name, 0, 1)
        item['rank'] = sum(item[name] for name in ('relevance_score', 'confusion_risk', 'evidence_quality'))
        text = item.get('text', '').strip()
        require(text and not any(ord(c) < 32 for c in text), 'Invalid terminology text')
        admitted.append(item)
    # Conflicting approved spellings for the same identity never reach a prompt.
    entities = {}
    for item in admitted:
        entities.setdefault(item.get('entity_id', item['text'].casefold()), set()).add(item['text'].casefold())
    admitted.sort(key=lambda item: (-item['rank'], item['id']))
    terms, seen, used = [], set(), 0
    for item in admitted:
        text = item['text'].strip()
        entity = item.get('entity_id', item['text'].casefold())
        reason = None
        if len(entities[entity]) > 1:
            reason = 'conflicting_approved_variants'
        elif text.casefold() in seen:
            reason = 'duplicate'
        elif target == 'cloud' and used + len(text.encode('utf-8')) + 4 > 500:
            reason = 'conservative_cloud_budget'
        if reason:
            excluded.append(dict(id=item['id'], reason=reason))
            continue
        terms.append(text); seen.add(text.casefold()); used += len(text.encode('utf-8')) + 4
    return dict(terms=terms, omitted=excluded, target=target,
                counter='local_tokenizer_at_preview' if target == 'local' else 'utf8_bytes_plus_4_per_term',
                conservative_token_upper_bound=used)


def fit_local(terms, tokenizer, budget):
    chosen, omitted = [], []
    for text in terms:
        if len(tokenizer.encode(', '.join(chosen + [text])).ids) <= budget:
            chosen.append(text)
        else:
            omitted.append(dict(text=text, reason='local_tokenizer_budget'))
    return dict(terms=chosen, omitted=omitted, budget=budget,
                tokens=len(tokenizer.encode(', '.join(chosen)).ids))
