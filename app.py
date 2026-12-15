import os, re, html, math, base64, secrets, binascii
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from collections import Counter
from fastapi import FastAPI, HTTPException, UploadFile, File, Request, Form
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

app=FastAPI(title='KOP Transcreve')
ROOT=Path(__file__).parent

@app.middleware('http')
async def protect_test(request: Request, call_next):
    password=os.getenv('TEST_PASSWORD')
    if password and request.url.path != '/health':
        valid=False
        try:
            scheme,encoded=request.headers.get('Authorization','').split(' ',1)
            valid=scheme.lower()=='basic' and secrets.compare_digest(base64.b64decode(encoded,validate=True),('teste:'+password).encode())
        except (ValueError,binascii.Error):
            pass
        if not valid:
            return PlainTextResponse('Acesso de teste protegido.',401,headers={'WWW-Authenticate':'Basic realm="KOP Transcreve"','Cache-Control':'no-store'})
    response=await call_next(request)
    response.headers['Cache-Control']='no-store'
    return response

@app.get('/health')
def health(): return {'status':'ok'}

@app.get('/')
def index(): return FileResponse(ROOT/'index.html')

@app.get('/api/status')
def status(): return {'link_enabled':bool(os.getenv('YOUTUBE_ACCESS_TOKEN') or os.getenv('ALLOW_UNOFFICIAL_CAPTIONS')=='1'),'media_enabled':True}

def video_id(value):
    value=value.strip()
    if re.fullmatch(r'[A-Za-z0-9_-]{11}',value): return value
    u=urlparse(value); host=(u.hostname or '').lower()
    if u.scheme not in ('http','https') or u.username or u.password: raise ValueError('Link inválido.')
    parts=u.path.strip('/').split('/')
    if host=='youtu.be': candidate=parts[0]
    elif host in ('youtube.com','www.youtube.com','m.youtube.com','music.youtube.com'):
        candidate=parse_qs(u.query).get('v',[''])[0] if u.path=='/watch' else (parts[1] if len(parts)>1 and parts[0] in ('shorts','live','embed') else '')
    else: candidate=''
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}',candidate): raise ValueError('Informe um link válido do YouTube.')
    return candidate

def seconds(s):
    return sum(float(x)*60**i for i,x in enumerate(reversed(s.replace(',','.').split(':'))))

def parse_subtitles(raw):
    raw=raw.replace('\ufeff','').replace('\r','')
    pattern=r'(?m)^\s*((?:\d+:)?\d{2}:\d{2}[,.]\d{3})\s*-->\s*((?:\d+:)?\d{2}:\d{2}[,.]\d{3})[^\n]*\n'
    rows=[]
    for m in re.finditer(pattern,raw):
        t=raw[m.end():].split('\n\n',1)[0].strip()
        t=' '.join(html.unescape(re.sub(r'<[^>]*>','',t)).split())
        if t: rows.append({'start':seconds(m[1]),'end':seconds(m[2]),'text':t})
    return rows

def result(rows,source,language='auto',vid=None):
    rows=[r for r in rows if r['text'].strip() and math.isfinite(r['start']) and math.isfinite(r['end']) and 0<=r['start']<=r['end']]
    if not rows: raise HTTPException(422,'Nenhuma legenda encontrada.')
    rows.sort(key=lambda r:r['start'])
    stop=set('para pelo pela com que uma uns umas dos das não por como mais mas isso esse esta este você seu sua seus suas são foi tem ter the and for you with that this from are have was not your but they all can will'.split())
    words=lambda t:[w for w in re.findall(r'[^\W\d_]+',t.lower()) if len(w)>2 and w not in stop]
    groups=[]; buf=[]; start=0
    for row in rows:
        if not buf: start=row['start']
        buf.append(row['text'])
        if len(' '.join(buf))>=240 or row['end']-start>=40:
            groups.append({'start':start,'text':' '.join(buf)});buf=[]
    if buf: groups.append({'start':start,'text':' '.join(buf)})
    counts=Counter(w for g in groups for w in words(g['text']))
    def score(g):
        ww=words(g['text']);return sum(math.log1p(counts[w]) for w in ww)/max(len(ww),1)**0.7
    summary=sorted(sorted(groups,key=score,reverse=True)[:5],key=lambda g:g['start'])
    return {'segments':rows,'source':source,'language':language,'video_id':vid,'duration':max(r['end'] for r in rows),'summary':summary}

class LinkRequest(BaseModel):
    url:str
    language:str='auto'
    authorized:bool=False

@app.post('/api/youtube')
def youtube(req:LinkRequest):
    if not req.authorized: raise HTTPException(400,'Confirme que possui autorização para utilizar o conteúdo.')
    if req.language not in {'auto','pt','en','es','fr','de','it','ja','ko','zh','ru','ar'}: raise HTTPException(400,'Idioma inválido.')
    try: vid=video_id(req.url)
    except ValueError as e: raise HTTPException(400,str(e))
    token=os.getenv('YOUTUBE_ACCESS_TOKEN')
    if token:
        import requests
        base='https://www.googleapis.com/youtube/v3/captions'
        headers={'Authorization':'Bearer '+token}
        try:
            r=requests.get(base,params={'part':'snippet','videoId':vid},headers=headers,timeout=25);r.raise_for_status()
            tracks=r.json().get('items',[])
            if not tracks: raise HTTPException(404,'Nenhuma legenda disponível.')
            track=next((t for t in tracks if t['snippet']['language'].split('-')[0]==req.language),tracks[0])
            params={'tfmt':'srt'};lang=track['snippet']['language']
            if req.language!='auto' and lang.split('-')[0]!=req.language: params['tlang']=req.language;lang=req.language
            r=requests.get(base+'/'+track['id'],params=params,headers=headers,timeout=30);r.raise_for_status()
            return result(parse_subtitles(r.text),'Legendas oficiais do YouTube',lang,vid)
        except requests.RequestException: raise HTTPException(502,'API oficial indisponível ou sem permissão. Confira o token OAuth e os direitos de edição.')
    if os.getenv('ALLOW_UNOFFICIAL_CAPTIONS')!='1':
        raise HTTPException(503,'A integração por link ainda não está habilitada. Importe legendas SRT/VTT para testar.')
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        import requests
        class TimeoutSession(requests.Session):
            def request(self,*args,**kwargs):
                kwargs.setdefault('timeout',20);return super().request(*args,**kwargs)
        tracks=list(YouTubeTranscriptApi(http_client=TimeoutSession()).list(vid))
        if not tracks: raise HTTPException(404,'Sem legendas disponíveis.')
        preferred=[t for t in tracks if req.language!='auto' and t.language_code.split('-')[0]==req.language]
        track=sorted(preferred or tracks,key=lambda t:t.is_generated)[0]
        if req.language!='auto' and track.language_code.split('-')[0]!=req.language:
            if not track.is_translatable: raise HTTPException(422,'Tradução indisponível.')
            track=track.translate(req.language)
        fetched=track.fetch()
        return result([{'start':s.start,'end':s.start+s.duration,'text':s.text} for s in fetched],'Legendas do YouTube (experimental)',fetched.language_code,vid)
    except HTTPException: raise
    except Exception as e:
        kind=type(e).__name__
        import logging
        logging.getLogger('uvicorn.error').warning('YouTube captions failure: %s',kind)
        if kind in ('IpBlocked','RequestBlocked','PoTokenRequired'):
            raise HTTPException(503,'O YouTube bloqueou a consulta deste servidor. Abra o vídeo no YouTube, escolha Mostrar transcrição e importe o texto autorizado.')
        if kind in ('TranscriptsDisabled','NoTranscriptFound'):
            raise HTTPException(404,'Não foi possível encontrar legendas para este vídeo. Verifique se a opção Mostrar transcrição aparece no YouTube.')
        if kind in ('VideoUnavailable','VideoUnplayable','AgeRestricted'):
            raise HTTPException(422,'Vídeo indisponível ou com restrição de acesso para este servidor.')
        if kind in ('NotTranslatable','TranslationLanguageNotAvailable'):
            raise HTTPException(422,'Tradução indisponível. Tente detectar o idioma automaticamente.')
        raise HTTPException(502,'Falha na consulta ao YouTube ('+kind+'). Tente importar a transcrição autorizada.')

class TextRequest(BaseModel):
    text:str
    authorized:bool=False

@app.post('/api/text')
def import_text(req:TextRequest):
    if not req.authorized: raise HTTPException(400,'Confirme a autorização de uso.')
    if len(req.text)>300000: raise HTTPException(413,'Texto acima do limite de 300 mil caracteres.')
    if not req.text.strip(): raise HTTPException(400,'Cole o texto da transcrição.')
    rows=[]; current=None; buf=[]
    for line in req.text.splitlines():
        line=line.strip()
        if not line: continue
        m=re.match(r'^\[?((?:\d{1,3}:)?\d{1,3}:\d{2})\]?\s*(.*)

@app.post('/api/subtitles')
def subtitles(file:UploadFile=File(...)):
    raw=file.file.read(10*1024*1024+1)
    if len(raw)>10*1024*1024: raise HTTPException(413,'Legenda acima de 10 MB.')
    try: txt=raw.decode('utf-8-sig')
    except UnicodeDecodeError: raise HTTPException(400,'Salve a legenda em UTF-8.')
    return result(parse_subtitles(txt),'Legenda importada')

@app.get('/api/demo')
def demo():
    return result([{'start':0,'end':4,'text':'Bem-vindo ao KOP Transcreve. Este é um exemplo de legenda.'},{'start':4,'end':10,'text':'Você pode importar arquivos SRT ou VTT e organizar o texto.'},{'start':10,'end':17,'text':'Pesquise, copie e exporte sua transcrição com marcações de tempo.'}],'Exemplo demonstrativo','pt')
,line)
        if m:
            if current is not None and buf: rows.append({'start':current,'end':current,'text':' '.join(buf)})
            current=seconds(m[1]);buf=[m[2]] if m[2] else []
        else: buf.append(line)
    if current is None:
        return result([{'start':0,'end':0,'text':req.text.strip()}],'Texto importado sem marcações')
    if buf: rows.append({'start':current,'end':current,'text':' '.join(buf)})
    for i,row in enumerate(rows[:-1]):
        row['end']=max(row['start'],rows[i+1]['start'])
    return result(rows,'Texto importado (horários originais; último fim desconhecido)')


@app.post('/api/subtitles')
def subtitles(file:UploadFile=File(...)):
    raw=file.file.read(10*1024*1024+1)
    if len(raw)>10*1024*1024: raise HTTPException(413,'Legenda acima de 10 MB.')
    try: txt=raw.decode('utf-8-sig')
    except UnicodeDecodeError: raise HTTPException(400,'Salve a legenda em UTF-8.')
    return result(parse_subtitles(txt),'Legenda importada')

@app.get('/api/demo')
def demo():
    return result([{'start':0,'end':4,'text':'Bem-vindo ao KOP Transcreve. Este é um exemplo de legenda.'},{'start':4,'end':10,'text':'Você pode importar arquivos SRT ou VTT e organizar o texto.'},{'start':10,'end':17,'text':'Pesquise, copie e exporte sua transcrição com marcações de tempo.'}],'Exemplo demonstrativo','pt')


# One short media transcription at a time, with temporary files only.
import tempfile, threading, subprocess, sys, time, json, shutil
media_lock=threading.Lock()
media_jobs={}
MEDIA_MAX=25*1024*1024

def run_media(jobid, folder, lang):
    try:
        output=Path(folder)/'output.json'
        p=subprocess.run([sys.executable,str(ROOT/'media_worker.py'),str(Path(folder)/'input.media'),lang,str(output)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=600)
        if p.returncode or not output.exists():
            raise ValueError('O motor foi interrompido. O servidor gratuito pode ter atingido o limite de memória.')
        obj=json.loads(output.read_text(encoding='utf-8'))
        if obj.get('error'): raise ValueError(obj['error'])
        value=result(obj['rows'],'Whisper · arquivo enviado',lang)
        with media_lock: media_jobs[jobid]={'state':'done','result':value,'finished':time.monotonic()}
    except subprocess.TimeoutExpired:
        with media_lock: media_jobs[jobid]={'state':'error','detail':'Limite de processamento atingido. Envie um trecho menor.','finished':time.monotonic()}
    except HTTPException as e:
        with media_lock: media_jobs[jobid]={'state':'error','detail':'Nenhuma fala reconhecida no arquivo.','finished':time.monotonic()}
    except ValueError as e:
        with media_lock: media_jobs[jobid]={'state':'error','detail':str(e),'finished':time.monotonic()}
    except Exception:
        with media_lock: media_jobs[jobid]={'state':'error','detail':'Não foi possível processar este arquivo.','finished':time.monotonic()}
    finally:
        shutil.rmtree(folder,ignore_errors=True)

@app.post('/api/media',status_code=202)
def media(file:UploadFile=File(...),language:str=Form('pt'),authorized:bool=Form(False)):
    if not authorized: raise HTTPException(400,'Confirme a autorização de uso.')
    if language not in {'auto','pt','en','es','fr','de','it'}: raise HTTPException(400,'Idioma inválido.')
    ext=Path(file.filename or '').suffix.lower()
    if ext not in {'.mp3','.wav','.m4a','.aac','.ogg','.opus','.flac','.mp4','.mov','.mkv','.webm','.avi','.mpeg','.mpg','.3gp','.m4v'}: raise HTTPException(400,'Formato não suportado.')
    if file.size is not None and file.size>MEDIA_MAX: raise HTTPException(413,'Arquivo acima de 25 MB.')
    with media_lock:
        now=time.monotonic()
        for k in list(media_jobs):
            if now-media_jobs[k].get('finished',now)>1800: media_jobs.pop(k,None)
        if any(j['state']=='running' for j in media_jobs.values()): raise HTTPException(429,'Já existe uma transcrição em andamento. Tente novamente.')
        if len(media_jobs)>=8:
            for k in list(media_jobs)[:-7]: media_jobs.pop(k,None)
        jobid=secrets.token_urlsafe(24)
        media_jobs[jobid]={'state':'running'}
    folder=None
    try:
        folder=tempfile.mkdtemp(prefix='kop-media-')
        total=0
        with open(Path(folder)/'input.media','wb') as out:
            while True:
                chunk=file.file.read(1024*1024)
                if not chunk: break
                total+=len(chunk)
                if total>MEDIA_MAX: raise HTTPException(413,'Arquivo acima de 25 MB.')
                out.write(chunk)
        if not total: raise HTTPException(400,'Arquivo vazio.')
        threading.Thread(target=run_media,args=(jobid,folder,language),daemon=True).start()
        return {'job_id':jobid,'state':'running'}
    except Exception:
        if folder: shutil.rmtree(folder,ignore_errors=True)
        with media_lock: media_jobs.pop(jobid,None)
        raise

@app.get('/api/media/{jobid}')
def media_status(jobid:str):
    with media_lock:
        job=media_jobs.get(jobid)
        if job is None: raise HTTPException(404,'Sessão expirada ou servidor reiniciado. Envie o arquivo novamente.')
        return job
