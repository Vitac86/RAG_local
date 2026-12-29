"""Limited local retrieval when the full vector index is missing.

The initial pass never calls a model. Reranking is opt-in and does not
write partial embeddings to the persistent index.
"""
from __future__ import annotations

from collections import Counter

import ollama_local as ai
from engine import (MAX_SEMANTIC, PAGE, Cancelled, conditions, escape, folded,
                    parse_query, render_for_embedding, summary, _dot)

_STOP=frozenset('где как чем какой какая какого какие каких какое или это для про при что мне есть'
                ' еще когда был были было найти найди покажи нужно сколько документ документах'.split())


def _words(terms):
    words=[]
    for term in terms:
        word=folded(term).strip(' ,!?;:')
        if word and word not in _STOP and (len(word)>=3 or any(c.isdigit() for c in word)):
            words.append(word)
    return list(dict.fromkeys(words or terms))[:8]


def _word_candidates(c,p,fts,terms,pairs):
    # Explicit field conditions are mandatory even if the free text contains
    # no matching substring. Do not rank unrelated rows on an empty query.
    where,args,_,_=conditions(p,fts and bool(pairs),True)
    base=' FROM rec r JOIN files f ON r.file=f.id '
    tests=where+(' AND ' if where else ' WHERE ')
    if pairs:
        rows=c.execute('SELECT r.id,r.body'+base+where+' ORDER BY r.id DESC LIMIT 3001',args)
        words=_words(terms)
        scores=[(sum(escape(w) in body for w in words),ident) for ident,body in rows]
        return [i for _,i in sorted(scores[:3000],reverse=True)[:MAX_SEMANTIC]],min(3000,len(scores)),len(scores)>MAX_SEMANTIC,words
    words=_words(terms)
    scores=Counter()
    clipped=False
    for word in words:
        token=escape(word)
        if fts and len(token)>=3:
            from_sql=' FROM grams JOIN rec r ON r.id=grams.rowid JOIN files f ON f.id=r.file '
            sql='SELECT r.id'+from_sql+tests+'grams MATCH ? AND instr(r.body,?)>0 ORDER BY grams.rowid DESC LIMIT 301'
            vals=[*args,'"'+token.replace('"','""')+'"',token]
        else:
            sql='SELECT r.id'+base+tests+'instr(r.body,?)>0 ORDER BY r.id DESC LIMIT 301'
            vals=[*args,token]
        for j,(ident,) in enumerate(c.execute(sql,vals)):
            if j==300:
                clipped=True
                break
            scores[ident]+=1
    return [i for i,_ in scores.most_common(MAX_SEMANTIC)],len(scores),clipped or len(scores)>MAX_SEMANTIC,words


def collect(index,params):
    from date_search import find_candidates,date_variants,topic_words
    terms,pairs=parse_query(params.get('q',''))
    if not terms and not pairs:
        raise ValueError('Введите вопрос, дату или условие поиска.')
    variants=date_variants(terms)
    hints=topic_words(terms) if variants else []
    with index.db() as c:
        c.execute('BEGIN')
        if variants:
            ids,seen,capped=find_candidates(c,params,index.fts,limit=MAX_SEMANTIC,scan_limit=3000)
            kind='По дате'
            marks=variants+hints
        else:
            ids,seen,capped,marks=_word_candidates(c,params,index.fts,terms,pairs)
            kind='По полям' if pairs else 'По словам'
        pool=[summary(index.get(c,i),marks,pairs) for i in ids]
    return page(dict(pool=pool,terms=marks,pairs=pairs,semantic=False,
                     question=' '.join(terms) or params.get('q',''),kind=kind,
                     inspected=seen,capped=capped,has_topic=bool(hints),rank_model=''),0)


def page(result,offset):
    pool=result['pool']
    start=max(0,min(max(0,len(pool)-1)//PAGE*PAGE,offset))
    return dict(result,hits=pool[start:start+PAGE],offset=start,page=PAGE,total=len(pool))


def rerank(index,result,model,cancel):
    pool=result['pool']
    if not pool:
        raise ValueError('Сначала найдите записи.')
    if len(pool)>MAX_SEMANTIC:
        raise ValueError('Слишком большая выборка.')
    # Never hold a SQLite reader open during an HTTP request.
    with index.db() as c:
        c.execute('BEGIN')
        texts=[render_for_embedding(index.get(c,h['id'])) for h in pool]
    def check():
        if cancel.is_set():
            raise Cancelled('Сортировка отменена.')
    check()
    vec=ai.embed([result['question']],model)[0]
    scores={}
    unique=list(dict.fromkeys(texts))
    for k in range(0,len(unique),4):
        check()
        group=unique[k:k+4]
        vectors=ai.embed(group,model)
        check()
        if len(vectors)!=len(group) or any(len(v)!=len(vec) for v in vectors):
            raise ai.OllamaError('Модель вернула неполный набор векторов.')
        for text,vector in zip(group,vectors):
            scores[text]=_dot(vec,vector)
    order=sorted(range(len(pool)),key=lambda i:scores[texts[i]],reverse=True)
    return page(dict(result,pool=[pool[i] for i in order],rank_model=model),0)

