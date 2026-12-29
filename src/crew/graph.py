"""AST symbol graph. Retrieval uses public code only; no oracle labels."""
import ast, re, json
from pathlib import Path
import networkx as nx

def terms(text):
    return set(re.findall(r'[a-z][a-z0-9_]{2,}',text.lower()))

def build(root):
    root=Path(root); g=nx.DiGraph(); chunks=[]
    for p in sorted((root/'src').rglob('*.py')):
        if p.is_symlink(): continue
        rel=p.relative_to(root).as_posix(); text=p.read_text(); lines=text.splitlines()
        g.add_node(rel,kind='file',path=rel)
        try: tree=ast.parse(text)
        except SyntaxError: continue
        def visit(nodes,parent):
            for n in nodes:
                if isinstance(n,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)):
                    ident=parent+'::'+n.name; end=getattr(n,'end_lineno',n.lineno)
                    # Class chunks exclude large method bodies; methods have their own nodes.
                    stop=min(end,n.lineno+12) if isinstance(n,ast.ClassDef) else end
                    chunk={'id':ident,'path':rel,'symbol':n.name,'start':n.lineno,'end':stop,'code':'\n'.join(lines[n.lineno-1:stop])}
                    chunks.append(chunk); g.add_node(ident,kind='symbol',path=rel,start=n.lineno,end=end)
                    g.add_edge(parent,ident,kind='contains')
                    for c in ast.walk(n):
                        if isinstance(c,ast.Call):
                            name=c.func.id if isinstance(c.func,ast.Name) else c.func.attr if isinstance(c.func,ast.Attribute) else None
                            if name: g.add_edge(ident,'call:'+name,kind='calls')
                    if isinstance(n,ast.ClassDef): visit(n.body,ident)
                elif isinstance(n,ast.ImportFrom) and n.module:
                    g.add_edge(rel,'module:'+n.module,kind='imports')
        visit(tree.body,rel)
    # Resolve call names to symbols, preserving ambiguity rather than inventing dispatch.
    for node in list(g):
        if node.startswith('call:'):
            for c in chunks:
                if c['symbol']==node[5:]: g.add_edge(node,c['id'],kind='may_resolve_to')
    return g,chunks

def retrieve(root,query,use_graph=True,max_chars=18000,strategy="v3",focus_paths=None):
    g,chunks=build(root); q=terms(query); focus=set(focus_paths or [])
    if strategy not in ('v3','adaptive'): raise ValueError('Unknown retrieval strategy')
    def score(c):
        words=terms(c['code']); path_words=terms(c['path'].replace('/',' ').replace('.',' '))
        explicit=20 if c['path'] in query else 0
        symbol=18 if c['symbol'] in query else 0
        return explicit+symbol+(24 if c['path'] in focus else 0)+4*len(q & path_words)+len(q & words)/(1+len(words)/90)
    ranked=sorted(chunks,key=lambda c:(-score(c),c['id']))
    seeds=[c['id'] for c in ranked[:3]]; selected=list(ranked[:3]); edges=[]
    if use_graph:
        for seed in seeds:
            # Neighbors include callers, callees, and containing files/classes.
            nearby=set(g.successors(seed))|set(g.predecessors(seed))
            for n in list(nearby):
                if n.startswith('call:'): nearby.update(g.successors(n))
            for c in ranked:
                if c['id'] in nearby and c not in selected: selected.append(c)
            edges.extend({'source':a,'target':b,'kind':d['kind']} for a,b,d in g.edges(data=True) if a==seed or b==seed)
    for c in ranked:
        if c not in selected: selected.append(c)
    if strategy == 'adaptive':
        # Cover explicitly named files and failure targets before broad graph expansion.
        paths=list(dict.fromkeys([c['path'] for c in ranked if c['path'] in query or c['path'] in focus]))
        out=[]; size=0; ids=set(); spans=set()
        def add(c):
            nonlocal size
            span=(c['path'],c['start'],c['end'])
            if c['id'] in ids or span in spans or size+len(c['code'])>max_chars or len(out)>=14: return
            out.append(c); ids.add(c['id']); spans.add(span); size+=len(c['code'])
        # One relevant symbol per named file; do not fill budget with one giant file.
        for path in paths:
            candidate=next((c for c in ranked if c['path']==path and len(c['code'])<=max_chars),None)
            if candidate: add(candidate)
        for c in selected[:3]: add(c)
        # Module headers preserve imports/constants; keep them smaller than whole files.
        for path in list(dict.fromkeys(paths+[c['path'] for c in out])):
            lines=(Path(root)/path).read_text().splitlines()
            first=min((c['start'] for c in chunks if c['path']==path),default=1)
            end=min(35,len(lines),max(1,first-1))
            add({'id':path+'::HEADER','path':path,'symbol':'HEADER','start':1,'end':end,'code':'\n'.join(lines[:end])})
        for c in selected: add(c)
        return {'graph_enabled':use_graph,'seeds':seeds,'nodes':g.number_of_nodes(),'edges':g.number_of_edges(),'relations':edges[:40] if use_graph else [],'chunks':out,'characters':size,'graph':nx.node_link_data(g,edges='links') if use_graph else None}
    # Explicit public source paths take precedence; complete files preserve imports,
    # dataclass fields, caller relationships and exact replacement anchors.
    out=[]; size=0; full_paths=set()
    for path in sorted({c['path'] for c in chunks if c['path'] in query}):
        body=(Path(root)/path).read_text()
        if size+len(body)<=max_chars:
            out.append({'id':path+'::FULL','path':path,'symbol':'FULL','start':1,
                        'end':len(body.splitlines()),'code':body})
            size+=len(body);full_paths.add(path)
    for c in selected:
        if c['path'] in full_paths: continue
        if size+len(c['code'])>max_chars: continue
        out.append(c); size+=len(c['code'])
        if len(out)>=12: break
    return {'graph_enabled':use_graph,'seeds':seeds,'nodes':g.number_of_nodes(),'edges':g.number_of_edges(),'relations':edges[:40] if use_graph else [],'chunks':out,'characters':size,'graph':nx.node_link_data(g,edges='links') if use_graph else None}
