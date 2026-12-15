import sys, json, wave, subprocess, os
from pathlib import Path

def main():
    import imageio_ffmpeg
    import numpy as np
    from pywhispercpp.model import Model
    src,lang,out=sys.argv[1:4]
    wav=Path(src).with_suffix('.wav')
    ff=imageio_ffmpeg.get_ffmpeg_exe()
    cmd=[ff,'-nostdin','-hide_banner','-loglevel','error','-protocol_whitelist','file,pipe','-format_whitelist','mov,mp3,wav,ogg,flac,matroska,webm,aac,avi,mpeg,mpegts,amr','-i',src,'-map','0:a:0','-vn','-sn','-dn','-t','91','-ac','1','-ar','16000','-c:a','pcm_s16le','-threads','1','-y',str(wav)]
    p=subprocess.run(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90)
    if p.returncode: raise ValueError('Arquivo inválido, formato incompatível ou vídeo sem áudio.')
    with wave.open(str(wav),'rb') as w:
        frames=w.getnframes()
        if frames>90*16000: raise ValueError('O teste gratuito aceita gravações de até 90 segundos. Envie um trecho menor.')
        if frames<1600: raise ValueError('O áudio é muito curto.')
        samples=np.frombuffer(w.readframes(frames),dtype='<i2').astype(np.float32)/32768.0
    if np.max(np.abs(samples))<0.0001: raise ValueError('O arquivo parece estar sem som.')
    model=Model('tiny-q5_1',models_dir='/tmp/kop-whisper-models',n_threads=1,print_progress=False,print_realtime=False,print_timestamps=False,language=lang,translate=False)
    segments=model.transcribe(samples)
    rows=[{'start':max(0,s.t0/100),'end':min(frames/16000,s.t1/100),'text':s.text.strip()} for s in segments if s.text.strip()]
    Path(out).write_text(json.dumps({'rows':rows,'language':lang},ensure_ascii=False),encoding='utf-8')

if __name__=='__main__':
    try: main()
    except ValueError as e:
        Path(sys.argv[3]).write_text(json.dumps({'error':str(e)}),encoding='utf-8')
    except Exception as e:
        Path(sys.argv[3]).write_text(json.dumps({'error':'Falha no motor de transcrição ('+type(e).__name__+').'}),encoding='utf-8')
