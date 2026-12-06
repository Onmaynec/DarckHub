"""Синтетический воспроизводимый замер SQLite. Не трогает пользовательские данные."""
import argparse
import json
import statistics
import sqlite3
import tempfile
import time
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from darckhub.storage import Storage
from darckhub.search_index import repo_candidate


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--rows',type=int,default=30000)
    args=parser.parse_args()
    if not 100<=args.rows<=100000:
        parser.error('100–100000 строк')
    with tempfile.TemporaryDirectory() as root:
        store=Storage(root)
        with store.connect() as db:
            db.execute("INSERT INTO users(username,password_hash,recovery_hash,created_at) VALUES('fixture','-','-',0)")
            started=time.perf_counter()
            db.executemany('INSERT INTO repositories(owner_id,name,description,language,visibility,storage_id,created_at,updated_at) VALUES(1,?,?,?,?,?,0,0)',
                ((f'fixture-{i}',f'Python система тестовых проектов {i}'+(' rare-needle-090' if i%137==0 else ''),
                  'Python','private' if i%3==0 else 'public',f'{i:032x}') for i in range(args.rows)))
            inserted=round(time.perf_counter()-started,3)
            enabled=db.fts_enabled
            result={'rows':args.rows,'sqlite':sqlite3.sqlite_version,'fts_available':enabled,'insert_seconds':inserted,'cases':[]}
            for term in ('rare-needle-090','Python','система','NOT-FOUND-090'):
                counts=[]
                case={'term':term}
                for mode in ('scan','fts'):
                    if mode=='fts' and not enabled:
                        continue
                    db.fts_enabled=mode=='fts'
                    extra,values=repo_candidate(db,term)
                    sql="""SELECT count(*) FROM repositories r JOIN users u ON u.id=r.owner_id
                        WHERE r.visibility='public' AND r.hidden=0 AND
                        (instr(dh_casefold(r.name),?)>0 OR instr(dh_casefold(u.username),?)>0 OR
                         instr(dh_casefold(r.description),?)>0)"""+extra
                    params=[term.casefold()]*3+values
                    counts.append(db.execute(sql,params).fetchone()[0])
                    samples=[]
                    for _ in range(15):
                        start=time.perf_counter()
                        db.execute(sql,params).fetchone()
                        samples.append((time.perf_counter()-start)*1000)
                    case[mode]={'median_ms':round(statistics.median(samples),3),
                                'p95_ms':round(sorted(samples)[-1],3)}
                assert len(set(counts))==1,case
                case['public_count']=counts[0]
                result['cases'].append(case)
            print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
