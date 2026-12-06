"""Локальный поиск по текущим снимкам. ACL каждого типа — до выдачи и подсчёта."""
from . import research as r, workspace as w
from .access import repository_read_sql
from . import search_index
from .collaboration import fail, identifier, value

KINDS={'publication':'Публикации','wiki':'Wiki','snippet':'Snippets','note':'Заметки'}
SORTS={'recent':'Сначала новые','oldest':'Сначала старые','title':'По названию'}


def filters(ctx,query):
    opts={key:r.search_value(query,key,limit) for key,limit in
          (('q',120),('tag',32),('author',32),('kind',16),('material',32),
           ('category',32),('language',32),('repo',20),('from',10),('to',10))}
    opts['tag']=opts['tag'].casefold();opts['author']=opts['author'].lower()
    opts['scope']=value(query,'scope','public')
    opts['sort']=value(query,'sort','recent')
    if opts['scope'] not in ('public','accessible') or opts['sort'] not in SORTS:
        fail('Некорректная область или сортировка')
    if opts['scope']=='accessible' and not ctx.user:
        fail('Войдите в аккаунт','403 Forbidden')
    for key,allowed in (('kind',KINDS),('material',r.KINDS),('category',r.CATEGORIES),('language',w.LANGUAGES)):
        if opts[key] and opts[key] not in allowed:
            fail('Некорректный фильтр поиска')
    if opts['repo']:
        opts['repo']=str(identifier(opts['repo']))
    low,high=r.date_bound(opts['from']),r.date_bound(opts['to'],True)
    if low is not None and high is not None and low>=high:
        fail('Начальная дата должна быть не позже конечной')
    return opts,low,high


def listing(db,ctx,query):
    opts,low,high=filters(ctx,query)
    user=r.uid(ctx);public=opts['scope']=='public'
    access,args=r.accessible_sql(None if public else user)
    repo_access,repo_args=repository_read_sql(None if public else user)
    pubs=access+(' AND '+r.public_sql() if public else '')
    # Все ветви имеют одинаковый набор колонок. Тело, код и заметки
    # участвуют в проверке совпадений, но не выводятся в общей выдаче.
    branches=[]
    def add(kind,source,acl,params,fields,search_fields,tag_query=None):
        if opts['kind'] and opts['kind']!=kind:
            return
        if opts['tag'] and not tag_query:
            return
        if (opts['material'] or opts['category']) and kind!='publication':
            return
        if opts['language'] and kind!='snippet':
            return
        if opts['repo'] and kind=='note':
            return
        expr={**fields,'kind':"'"+kind+"'"}
        where=[acl];p=list(params)
        if opts['q']:
            aliases={'u':'users','ru':'users','r':'repositories','n':'research_notes',
                     'p':'research_wiki_pages','f':'research_note_folders',
                     'v':{'publication':'research_revisions','snippet':'research_snippet_revisions','wiki':'research_wiki_revisions'}.get(kind)}
            tests=[]
            for field in search_fields:
                if field=="COALESCE(f.name,'')":
                    alias,column='f','name'
                else:
                    alias,column=field.split('.')
                condition,values=search_index.field(db,opts['q'],aliases[alias],alias,column)
                tests.append(condition)
                p.extend(values)
            if tag_query:
                table={'publication':'research_revision_tags','snippet':'research_snippet_revision_tags',
                       'note':'research_note_tags'}[kind]
                condition,values=search_index.field(db,opts['q'],table,'t','tag')
                tests.append('EXISTS('+tag_query+' AND '+condition+')')
                p.extend(values)
            where.append('('+' OR '.join(tests)+')')
        if opts['tag']:
            where.append('EXISTS('+tag_query+' AND t.tag=?)');p.append(opts['tag'])
        for key in ('author','repo','material','category','language'):
            if opts[key]:
                where.append(expr['repo_id' if key=='repo' else key]+'=?')
                p.append(int(opts[key]) if key=='repo' else opts[key])
        if low is not None: where.append(expr['stamp']+'>=?');p.append(low)
        if high is not None: where.append(expr['stamp']+'<?');p.append(high)
        columns=','.join(expr[k]+' AS '+k for k in
            ('kind','item','title','summary','author','scope','repo_id','repo_owner',
             'repo_name','slug','stamp','revision','material','category','language'))
        branches.append(('SELECT '+columns+source+' WHERE '+' AND '.join('('+clause+')' for clause in where),p))

    linked={'item':'p.id','title':'v.title','author':'u.username','scope':'p.scope',
            'repo_id':'p.repo_id','repo_owner':"COALESCE(ru.username,'')",
            'repo_name':"COALESCE(r.name,'')",'slug':"''",'stamp':'v.created_at',
            'revision':'v.revision','material':"''",'category':"''",'language':"''"}
    add('publication',r.PUBLISHED,"p.hidden=0 AND p.state='published' AND "+pubs,args,
        {**linked,'summary':'v.abstract','material':'v.kind','category':'v.category'},
        ('v.title','v.abstract','v.body','u.username'),
        'SELECT 1 FROM research_revision_tags t WHERE t.publication_id=p.id AND t.revision=p.published_revision')
    add('snippet',w.SNIP_JOIN,'p.hidden=0 AND '+pubs,args,
        {**linked,'summary':'v.description','language':'v.language'},
        ('v.title','v.description','v.code','u.username'),
        'SELECT 1 FROM research_snippet_revision_tags t WHERE t.snippet_id=p.id AND t.revision=p.head_revision')
    add('wiki',w.WIKI_JOIN+' JOIN repositories r ON r.id=p.repo_id JOIN users ru ON ru.id=r.owner_id',
        repo_access,repo_args,
        {**linked,'scope':"'repository'",'summary':"''",'slug':'p.slug'},
        ('v.title','v.body','p.slug','u.username','r.name','ru.username'))
    if not public and user is not None:
        add('note',w.NOTE_JOIN+' JOIN users u ON u.id=n.owner_id','n.owner_id=? AND n.archived=0',[user],
            {**linked,'item':'n.id','title':'n.title','summary':"''",'scope':"'personal'",
             'repo_id':'NULL','repo_owner':"''",'repo_name':"''",'stamp':'n.updated_at','revision':'n.version'},
            ('n.title','n.body','u.username',"COALESCE(f.name,'')"),
            'SELECT 1 FROM research_note_tags t WHERE t.note_id=n.id')
    page=r.page_number(value(query,'page','1'))
    if not branches:
        return [],0,page,opts,{}
    union=' FROM ('+' UNION ALL '.join(sql for sql,_ in branches)+')'
    params=[p for _,args in branches for p in args]
    counts={row['kind']:row['n'] for row in db.execute('SELECT kind,count(*) n'+union+' GROUP BY kind',params)}
    total=sum(counts.values())
    order={'recent':'stamp DESC,kind,item DESC','oldest':'stamp ASC,kind,item ASC',
           'title':'dh_casefold(title),kind,item'}[opts['sort']]
    rows=db.execute('SELECT *'+union+' ORDER BY '+order+' LIMIT ? OFFSET ?',
                    params+[r.PAGE_SIZE,(page-1)*r.PAGE_SIZE]).fetchall()
    return rows,total,page,opts,counts
