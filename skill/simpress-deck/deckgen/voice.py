#!/usr/bin/env python3
"""simpress-deck voice: 발표자 노트를 음성(mp3)으로 만들어 발표 HTML에 넣는다.

  python voice.py out/deck.html                 # 노트 → mp3 → 같은 HTML에 넣음 (다시 돌려도 안전)
  python voice.py out/deck.html -o booth.html   # 다른 파일로 저장
  python voice.py out/deck.html --speak ko      # 노트의 한국어 부분을 읽음

발표 화면에서
  - 툴바 ▶ (autoplay) 켜기: 장마다 음성이 끝나면 다음 장으로, 마지막 장 뒤에는 처음으로 무한 반복.
    노트가 없는 장은 --default 초만큼 머문다.
  - ▶ 끄기(||): 음성 멈춤, 발표자가 방향키·클릭으로 직접 진행 (음성 없음).
  - deck.html?autoplay=1 로 열면 바로 자동 진행(전시용). 브라우저가 소리를 막으면 화면을 한 번 클릭.

음성 엔진: Supertonic 3 (ONNX, CPU에서 빠름), 영어·한국어 모두 기본 목소리 M1.
준비 점검·설치:
  python voice.py --check       # 필요한 것이 있는지만 확인 (없으면 종료 코드 1)
  python voice.py --install     # 없는 파이썬 패키지(supertonic, ffmpeg 대용 imageio-ffmpeg)를 pip로 설치
  첫 음성 생성 때 Supertonic 모델(약 400MB)을 Hugging Face에서 받는다 (~/.cache/supertonic3).
한국어를 Voicebox 프로필(Qwen3-TTS 목소리 복제)로 만들려면 --ko-profile profile.voicebox.zip
  (pip install qwen-tts torch, 느림: CPU에서 음성 1초당 수 초~10초)
"""
import argparse
import base64
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

CACHE = Path(os.environ.get('SIMPRESS_VOICE_CACHE', Path.home() / '.cache' / 'simpress-voice'))
MARK_A, MARK_B = '<!--zc-voice-->', '<!--/zc-voice-->'
STEP_RE = re.compile(r'<div id="(step-\d+)" class="step"[^>]*>(?:<div class="notes">(.*?)</div>)?</div>', re.S)
SEP_RE = re.compile(r'\n\s*[—–-]{1,2}\s*[^\n—–]{1,20}?\s*[—–-]{1,2}\s*\n')   # "— 한국어 —" 구분선
HANGUL = re.compile(r'[가-힣]')


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ── 노트 읽기 ─────────────────────────────────────────────
def read_notes(doc):
    """{step-id: 노트 원문}  (노트 없는 장은 빠짐)"""
    out = {}
    for sid, raw in STEP_RE.findall(doc):
        t = html.unescape(re.sub(r'<[^>]+>', '', re.sub(r'<br\s*/?>', '\n', raw))).strip()
        if t:
            out[sid] = t
    return out


def lang_of(text):
    letters = re.findall(r'[A-Za-z가-힣]', text)
    return 'ko' if letters and len(HANGUL.findall(text)) / len(letters) > 0.3 else 'en'


def pick_part(note, speak):
    """노트에서 읽을 부분과 언어. speak: first(주 언어) | ko | en"""
    parts = [p.strip() for p in SEP_RE.split('\n' + note + '\n') if p.strip()]
    if speak == 'first' or len(parts) == 1:
        p = parts[0]
        return p, lang_of(p)
    for p in parts:
        if lang_of(p) == speak:
            return p, speak
    return parts[0], lang_of(parts[0])


def clean(text):
    text = re.sub(r'[*_#`>|]+', ' ', text)          # 마크다운 기호
    text = re.sub(r'\s*[—–]\s*', ', ', text)         # 대시는 쉼표처럼 쉬게
    text = re.sub(r'\(\s*\)', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


# ── 준비 점검 ─────────────────────────────────────────────
def has_module(name):
    import importlib.util
    return importlib.util.find_spec(name) is not None


def ffmpeg_exe():
    """PATH의 ffmpeg, 없으면 pip 패키지 imageio-ffmpeg에 든 ffmpeg"""
    exe = shutil.which('ffmpeg')
    if exe:
        return exe
    if has_module('imageio_ffmpeg'):
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None
    return None


def model_dir():
    return Path(os.environ.get('SUPERTONIC_CACHE_DIR') or Path.home() / '.cache' / 'supertonic3')


def requirements(qwen):
    """[(이름, 있음?, pip 패키지 또는 None, 안내)]"""
    reqs = [
        ('supertonic', has_module('supertonic'), 'supertonic', '음성 엔진'),
        ('soundfile', has_module('soundfile'), 'soundfile', 'wav 쓰기'),
        ('ffmpeg', ffmpeg_exe() is not None, 'imageio-ffmpeg', 'mp3 변환 (PATH의 ffmpeg 또는 pip imageio-ffmpeg)'),
    ]
    if qwen:
        reqs += [('qwen_tts', has_module('qwen_tts'), 'qwen-tts', '--ko-profile 목소리 복제'),
                 ('torch', has_module('torch'), 'torch', '--ko-profile 목소리 복제')]
    return reqs


def preflight(qwen, install, report):
    reqs = requirements(qwen)
    missing = [r for r in reqs if not r[1]]
    if report or missing:
        log('python: %s' % sys.executable)
        for name, ok, _, why in reqs:
            log('  %s %-11s %s' % ('✓' if ok else '✗', name, why))
        md = model_dir()
        got = md.exists() and any(md.rglob('*.onnx'))
        log('  %s %-11s %s' % ('✓' if got else '·', 'model', '%s%s' % (md, '' if got else ' — 없음: 첫 생성 때 약 400MB 내려받음')))
    if not missing:
        return True
    pkgs = [r[2] for r in missing]
    if not install:
        log('\n없는 것이 있습니다. 설치: %s -m pip install %s' % (sys.executable, ' '.join(pkgs)))
        log('또는 python voice.py --install')
        return False
    log('\n설치: pip install %s' % ' '.join(pkgs))
    r = subprocess.run([sys.executable, '-m', 'pip', 'install', '-q'] + pkgs)
    if r.returncode != 0:
        log('pip 설치 실패. 프록시 뒤라면 HTTPS_PROXY를 설정하고 다시 시도하세요.')
        return False
    import importlib
    importlib.invalidate_caches()
    still = [r[0] for r in requirements(qwen) if not r[1]]
    if still:
        log('설치 후에도 없음: %s' % ', '.join(still))
        return False
    log('설치 완료')
    return True


# ── 음성 엔진 ─────────────────────────────────────────────
class Supertonic:
    def __init__(self, voice, speed, steps):
        from supertonic import TTS
        try:
            self.tts = TTS()
        except Exception as e:
            sys.exit('Supertonic 모델을 불러오지 못했습니다: %s\n'
                     '  - 첫 실행이면 Hugging Face(huggingface.co)에서 약 400MB를 받습니다. 프록시 뒤라면 HTTPS_PROXY를 설정하세요.\n'
                     '  - 인터넷이 막힌 PC라면 다른 PC의 %s 폴더를 같은 위치에 복사하거나, SUPERTONIC_CACHE_DIR로 그 폴더를 지정하세요.'
                     % (e, model_dir()))
        self.style = self.tts.get_voice_style(voice) if not voice.endswith('.json') else self.tts.get_voice_style_from_path(voice)
        self.speed, self.steps = speed, steps
        self.sr = self.tts.sample_rate

    def __call__(self, text, lang):
        import numpy as np
        wav, _ = self.tts.synthesize(text, voice_style=self.style, lang=lang, speed=self.speed, total_steps=self.steps)
        return np.asarray(wav, dtype=np.float32).reshape(-1), self.sr


class QwenClone:
    """Voicebox 프로필 zip(참조 wav + 대본)으로 Qwen3-TTS 목소리 복제"""
    LANG = {'ko': 'korean', 'en': 'english'}

    def __init__(self, profile, model):
        import torch
        from qwen_tts import Qwen3TTSModel
        z = zipfile.ZipFile(profile)
        samples = json.loads(z.read('samples.json'))
        name, text = next(iter(samples.items()))
        d = CACHE / 'profiles' / Path(profile).stem
        d.mkdir(parents=True, exist_ok=True)
        wav = d / Path(name).name
        if not wav.exists():
            wav.write_bytes(z.read('samples/' + name))
        torch.set_num_threads(os.cpu_count() or 4)
        log('Qwen3-TTS 로딩:', model)
        self.m = Qwen3TTSModel.from_pretrained(model, device_map='cpu', dtype=torch.float32)
        self.prompt = self.m.create_voice_clone_prompt(ref_audio=str(wav), ref_text=text)

    def __call__(self, text, lang):
        import numpy as np
        wavs, sr = self.m.generate_voice_clone(text=text, language=self.LANG.get(lang, lang), voice_clone_prompt=self.prompt)
        return np.asarray(wavs[0], dtype=np.float32), sr


def to_mp3(wav, sr, dst, bitrate):
    import soundfile as sf
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, 'a.wav')
        sf.write(src, wav, sr)
        subprocess.run([ffmpeg_exe(), '-y', '-loglevel', 'error', '-i', src, '-ac', '1', '-b:a', bitrate, str(dst)], check=True)


def duration(mp3):
    """ffmpeg -i 의 'Duration: 00:00:47.30' 줄로 길이를 읽음 (ffprobe 없이)"""
    r = subprocess.run([ffmpeg_exe(), '-hide_banner', '-i', str(mp3)], capture_output=True, text=True)
    m = re.search(r'Duration:\s*(\d+):(\d+):([\d.]+)', r.stderr)
    if not m:
        sys.exit('mp3 길이를 읽지 못했습니다: %s' % mp3)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


# ── 발표 화면 런타임 (HTML에 들어감) ──────────────────────
RUNTIME = r"""
(function(){
if(document.body.classList.contains('zc-preview'))return;            // 발표자 콘솔 미리보기 안에서는 끔
var V=JSON.parse(document.getElementById('zc-voice-data').textContent);
var api=impress();
var EN=!/^ko/i.test(document.documentElement.lang||'');   // 내보낸 발표 화면의 언어를 따름
var M=EN?{tap:'🔊 Click to turn on the voice',off:'Stop autoplay (A)',on:'Autoplay with voice (A)'}:{tap:'🔊 클릭하면 음성이 나옵니다',off:'자동 진행 끄기 (A)',on:'자동 진행 — 음성 (A)'};
var playing=false,timer=null,audio=new Audio(),urls={};
function src(id){                                                     // base64 → blob URL (한 번만)
  if(!urls[id]){var b=atob(V.steps[id].mp3),u=new Uint8Array(b.length);for(var i=0;i<b.length;i++)u[i]=b.charCodeAt(i);
    urls[id]=URL.createObjectURL(new Blob([u],{type:'audio/mpeg'}));}
  return urls[id];
}
function stop(){clearTimeout(timer);timer=null;audio.onended=null;audio.pause();}
function advance(){
  if(!playing)return;
  var cur=document.querySelector('.step.active');
  if(V.skipOverview&&cur&&cur.nextElementSibling&&!cur.nextElementSibling.classList.contains('step'))api.goto('step-1');
  else api.next();
}
function run(step){
  stop();if(!playing||!step)return;
  var v=V.steps[step.id],wait=V.lead*1000;            // stepenter는 화면 이동이 끝난 뒤 옴
  if(!v){timer=setTimeout(advance,(step.id==='overview'?V.overview:V.def)*1000);return;}
  timer=setTimeout(function(){
    var done=false,fin=function(){if(done)return;done=true;clearTimeout(timer);timer=setTimeout(advance,V.tail*1000);};
    audio.onended=fin;audio.src=src(step.id);audio.currentTime=0;
    timer=setTimeout(fin,(v.dur+2)*1000);                              // 소리가 막혀도 그 시간만큼 지나면 넘어감
    var p=audio.play();if(p&&p.catch)p.catch(needClick);
  },wait);
}
function needClick(){                                                 // 브라우저 자동재생 차단: 한 번 클릭하면 소리 시작
  if(document.getElementById('zc-voice-tap'))return;
  var d=document.createElement('div');d.id='zc-voice-tap';d.textContent=M.tap;
  d.style.cssText='position:fixed;inset:0;z-index:200;display:flex;align-items:flex-end;justify-content:center;padding-bottom:6vh;cursor:pointer;font:600 18px -apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;color:#fff;text-shadow:0 1px 6px #000';
  d.addEventListener('click',function(e){e.stopPropagation();d.remove();run(document.querySelector('.step.active'));},true);
  document.body.appendChild(d);
}
var btn=document.getElementById('impress-autoplay-playpause');
if(btn){var nb=btn.cloneNode(true);btn.parentNode.replaceChild(nb,btn);btn=nb;}  // 기본 타이머 autoplay 대신 음성 길이로 진행
function label(){if(btn){btn.innerHTML=playing?'||':'&#9654;';btn.title=playing?M.off:M.on;}}
function toggle(on){playing=on===undefined?!playing:on;label();if(playing)run(document.querySelector('.step.active'));else stop();}
if(btn)btn.addEventListener('click',function(e){e.stopPropagation();toggle();btn.blur();});
document.addEventListener('keydown',function(e){if(e.code==='KeyA'&&!e.metaKey&&!e.ctrlKey&&!e.altKey&&!e.repeat)toggle();});
document.addEventListener('impress:stepenter',function(e){run(e.target);});
document.addEventListener('impress:stepleave',function(){if(!playing)stop();});
label();
if(/[?&]autoplay=1/.test(location.search))toggle(true);
})();
"""


def inject(doc, data):
    doc = re.sub(re.escape(MARK_A) + r'.*?' + re.escape(MARK_B) + r'\n?', '', doc, flags=re.S)
    block = (MARK_A + '<script type="application/json" id="zc-voice-data">' + json.dumps(data) + '</script>'
             + '<script>' + RUNTIME + '</script>' + MARK_B + '\n')
    i = doc.rfind('</body>')
    return doc[:i] + block + doc[i:] if i >= 0 else doc + block


def main():
    ap = argparse.ArgumentParser(description='simpress 발표자 노트 → 음성 → 자동 진행 HTML')
    ap.add_argument('html', nargs='?', help='simpress 발표 HTML (build.js 결과)')
    ap.add_argument('-o', '--out', help='저장할 HTML (기본: 입력 파일에 덮어씀)')
    ap.add_argument('--voice', default='M1', help='Supertonic 목소리 M1–M5/F1–F5 또는 스타일 json (기본 M1)')
    ap.add_argument('--speak', default='first', choices=['first', 'ko', 'en'],
                    help='노트에서 읽을 부분: first=주 언어(기본), ko=한국어, en=영어')
    ap.add_argument('--speed', type=float, default=1.05, help='말 빠르기 (기본 1.05)')
    ap.add_argument('--steps', type=int, default=8, help='Supertonic 품질 단계 (기본 8, 높을수록 느리고 깨끗)')
    ap.add_argument('--default', type=float, default=6, help='노트 없는 장에 머무는 초 (기본 6)')
    ap.add_argument('--overview', type=float, default=4, help='전체 보기에 머무는 초 (기본 4)')
    ap.add_argument('--skip-overview', action='store_true', help='반복할 때 전체 보기를 건너뜀')
    ap.add_argument('--lead', type=float, default=0.4, help='장에 도착한 뒤 말을 시작하기까지 초 (기본 0.4)')
    ap.add_argument('--tail', type=float, default=1.0, help='음성이 끝난 뒤 넘어가기 전 여유 초 (기본 1)')
    ap.add_argument('--bitrate', default='64k', help='mp3 비트레이트 (기본 64k)')
    ap.add_argument('--ko-profile', help='한국어를 이 Voicebox 프로필(zip)로 복제해서 읽음 (Qwen3-TTS, 느림)')
    ap.add_argument('--qwen-model', default='Qwen/Qwen3-TTS-12Hz-1.7B-Base')
    ap.add_argument('--list', action='store_true', help='장마다 읽을 언어·글자 수만 보여 주고 끝냄')
    ap.add_argument('--check', action='store_true', help='필요한 것(패키지·ffmpeg·모델)이 있는지만 확인')
    ap.add_argument('--install', action='store_true', help='없는 파이썬 패키지를 pip로 설치한 뒤 계속')
    a = ap.parse_args()

    if a.check or a.install or not a.list:
        ok = preflight(bool(a.ko_profile), a.install, a.check)
        if a.check or (a.install and not a.html):
            sys.exit(0 if ok else 1)
        if not ok:
            sys.exit(1)
    if not a.html:
        ap.error('발표 HTML 경로를 주세요.')
    src = Path(a.html)
    doc = src.read_text(encoding='utf-8')
    notes = read_notes(doc)
    total = len(re.findall(r'<div id="step-\d+" class="step"', doc))
    jobs = {}
    for sid, note in notes.items():
        text, lang = pick_part(note, a.speak)
        jobs[sid] = (clean(text), lang)
    log('슬라이드 %d장 중 노트 %d장' % (total, len(jobs)))
    if a.list:
        for sid, (t, l) in sorted(jobs.items(), key=lambda kv: int(kv[0][5:])):
            print('%-8s %s %4d자  %s' % (sid, l, len(t), t[:50]))
        return

    CACHE.mkdir(parents=True, exist_ok=True)
    engines = {}

    def engine(lang):
        key = 'qwen' if (lang == 'ko' and a.ko_profile) else 'st'
        if key not in engines:
            engines[key] = QwenClone(a.ko_profile, a.qwen_model) if key == 'qwen' else Supertonic(a.voice, a.speed, a.steps)
        return key, engines[key]

    steps = {}
    for sid, (text, lang) in sorted(jobs.items(), key=lambda kv: int(kv[0][5:])):
        who = ('qwen:' + Path(a.ko_profile).name + a.qwen_model) if (lang == 'ko' and a.ko_profile) else \
              ('st:%s:%s:%s' % (a.voice, a.speed, a.steps))
        h = hashlib.sha1(('%s|%s|%s|%s' % (who, lang, a.bitrate, text)).encode()).hexdigest()[:16]
        mp3 = CACHE / (h + '.mp3')
        if mp3.exists():
            log('%-8s %s 캐시' % (sid, lang))
        else:
            key, eng = engine(lang)
            log('%-8s %s 생성 중 (%s, %d자)...' % (sid, lang, 'Qwen3' if key == 'qwen' else 'Supertonic ' + a.voice, len(text)))
            wav, sr = eng(text, lang)
            to_mp3(wav, sr, mp3, a.bitrate)
        d = duration(mp3)
        steps[sid] = {'dur': round(d, 2), 'mp3': base64.b64encode(mp3.read_bytes()).decode()}
        log('%-8s %.1f초' % (sid, d))

    data = {'steps': steps, 'def': a.default, 'overview': a.overview, 'tail': a.tail, 'lead': a.lead, 'skipOverview': a.skip_overview}
    out = Path(a.out) if a.out else src
    out.write_text(inject(doc, data), encoding='utf-8')
    talk = sum(s['dur'] for s in steps.values())
    log('저장: %s (%.1f MB) — 음성 %d장 %.0f초, 노트 없는 장 %d장' % (out, out.stat().st_size / 1e6, len(steps), talk, total - len(steps)))


if __name__ == '__main__':
    main()
