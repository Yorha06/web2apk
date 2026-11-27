"""Native Windows/Python build backend. No WSL, Bash, shell utilities or make.sh."""
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import urljoin
import os, re, shutil, subprocess, sys, json, xml.sax.saxutils as xmlutils, glob, urllib.request, zipfile
SOURCE_ROOT=Path(__file__).resolve().parent
OUTPUT=SOURCE_ROOT/'output'
ROOT=OUTPUT/'build-workspace'
TOOLCHAIN=OUTPUT/'toolchain'
AUTO_JDK=TOOLCHAIN/'jdk'
AUTO_SDK=TOOLCHAIN/'android-sdk'
JAVA_PKG='com.myexample.webtoapk'

def prepare_workspace():
    ROOT.mkdir(parents=True, exist_ok=True)
    for name in ('src','gradle','gradle.properties','settings.gradle','default.conf'):
        source=SOURCE_ROOT/name; target=ROOT/name
        if source.is_dir():
            if target.exists(): shutil.rmtree(target)
            shutil.copytree(source,target)
        elif source.is_file(): shutil.copy2(source,target)
    (OUTPUT).mkdir(exist_ok=True)


def log(s): print(s, flush=True)
def run(cmd, env=None):
    log('> '+' '.join(map(str,cmd)))
    p=subprocess.Popen(list(map(str,cmd)),cwd=ROOT,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors='replace')
    for line in p.stdout: log(line.rstrip())
    rc=p.wait()
    if rc: raise RuntimeError(f'Command failed (exit {rc}): {cmd[0]}')

def _download(url, dest, label):
    dest=Path(dest); dest.parent.mkdir(parents=True,exist_ok=True)
    log(f'[SETUP] Downloading {label}...')
    req=urllib.request.Request(url,headers={'User-Agent':'Website-to-APK setup'})
    with urllib.request.urlopen(req,timeout=90) as response, open(dest,'wb') as f:
        total=int(response.headers.get('Content-Length') or 0); done=0
        while True:
            chunk=response.read(1024*1024)
            if not chunk: break
            f.write(chunk); done+=len(chunk)
            if total: log(f'[SETUP] {label}: {done*100//total}%')
    return dest

def java_home():
    jh=os.environ.get('JAVA_HOME')
    candidates=[Path(jh)] if jh else []
    candidates += [AUTO_JDK,Path(r'C:\Program Files\Java\jdk-21'),Path(r'C:\Program Files\Java\jdk-17')]
    chosen=next((p for p in candidates if p and (p/'bin'/'javac.exe').is_file()),None)
    if not chosen:
        javac=shutil.which('javac'); chosen=Path(javac).resolve().parent.parent if javac else None
    if not chosen:
        if os.name!='nt': raise RuntimeError('JDK 17+ is not available. Automatic setup only supports Windows.')
        log('[SETUP] JDK 17 is not installed; starting automatic installation.')
        archive=TOOLCHAIN/'temurin-jdk17.zip'; _download('https://api.adoptium.net/v3/binary/latest/17/ga/windows/x64/jdk/hotspot/normal/eclipse',archive,'JDK 17')
        temp=TOOLCHAIN/'jdk-extract'; shutil.rmtree(temp,ignore_errors=True); temp.mkdir(parents=True)
        with zipfile.ZipFile(archive) as z: z.extractall(temp)
        folders=[p for p in temp.iterdir() if p.is_dir()]
        if not folders: raise RuntimeError('The JDK archive is empty or corrupted.')
        shutil.rmtree(AUTO_JDK,ignore_errors=True); shutil.move(str(folders[0]),str(AUTO_JDK)); shutil.rmtree(temp,ignore_errors=True); archive.unlink(missing_ok=True)
        chosen=AUTO_JDK
    javaexe=chosen/'bin'/'java.exe'; javacexe=chosen/'bin'/'javac.exe'
    if not javaexe.is_file() or not javacexe.is_file(): raise RuntimeError(f'Incomplete JDK: {chosen}')
    probe=subprocess.run([str(javaexe),'-version'],capture_output=True,text=True,timeout=15)
    match=re.search(r'version "?(\d+)',probe.stderr+' '+probe.stdout)
    if not match or int(match.group(1))<17: raise RuntimeError('JDK version 17 or newer is required.')
    return chosen

def _sdkmanager_path(sdk):
    for p in (sdk/'cmdline-tools'/'latest'/'bin'/'sdkmanager.bat',sdk/'cmdline-tools'/'bin'/'sdkmanager.bat'):
        if p.is_file(): return p
    return None

def sdk_root():
    candidates=[Path(x) for x in (os.environ.get('ANDROID_HOME'),os.environ.get('ANDROID_SDK_ROOT')) if x]+[AUTO_SDK]
    for p in candidates:
        if (p/'platforms'/'android-36').is_dir() and (p/'build-tools'/'35.0.0').is_dir(): return p
    if os.name!='nt': raise RuntimeError('Android SDK platform 36 and build-tools 35.0.0 are not available; automatic setup is Windows-only.')
    sdk=AUTO_SDK; sdk.mkdir(parents=True,exist_ok=True); mgr=_sdkmanager_path(sdk)
    if not mgr:
        log('[SETUP] Android command-line tools not found; looking up the official Google download URL...')
        page=urllib.request.urlopen('https://developer.android.com/studio#command-line-tools-only',timeout=30).read().decode('utf-8','replace')
        urls=re.findall(r'https://dl\.google\.com/android/repository/commandlinetools-win-[0-9]+_latest\.zip',page)
        if not urls: urls=['https://dl.google.com/android/repository/commandlinetools-win-15859902_latest.zip']
        archive=sdk/'commandlinetools.zip'; _download(urls[0],archive,'Android SDK command-line tools')
        tmp=sdk/'cmdline-tools'/'extract-temp'; tmp.parent.mkdir(parents=True,exist_ok=True)
        with zipfile.ZipFile(archive) as z: z.extractall(tmp)
        inner=tmp/'cmdline-tools'
        if not inner.is_dir(): raise RuntimeError('The command-line tools archive does not contain the expected folder.')
        latest=sdk/'cmdline-tools'/'latest'; shutil.rmtree(latest,ignore_errors=True); shutil.move(str(inner),str(latest)); shutil.rmtree(tmp,ignore_errors=True); archive.unlink(missing_ok=True)
        mgr=_sdkmanager_path(sdk)
    if not mgr: raise RuntimeError('sdkmanager was not found after installation.')
    jh=java_home(); env=os.environ.copy(); env.update({'JAVA_HOME':str(jh),'ANDROID_HOME':str(sdk),'ANDROID_SDK_ROOT':str(sdk),'PATH':str(jh/'bin')+os.pathsep+env.get('PATH','')})
    log('[SETUP] Installing Android platform 36, build-tools 35.0.0, platform-tools and accepting licenses...')
    licenses=subprocess.run([str(mgr),'--sdk_root='+str(sdk),'--licenses'],input='y\n'*80,capture_output=True,text=True,env=env,timeout=300)
    if licenses.returncode: log('[SETUP] Warning from the license process: '+licenses.stderr+' '+licenses.stdout)
    p=subprocess.run([str(mgr),'--sdk_root='+str(sdk),'platform-tools','platforms;android-36','build-tools;35.0.0'],capture_output=True,text=True,env=env,timeout=1200)
    log(p.stdout); log(p.stderr)
    if p.returncode: raise RuntimeError(f'Android SDK installation failed with code {p.returncode}. Check your internet connection and Windows permissions.')
    if not (sdk/'platforms'/'android-36').is_dir() or not (sdk/'build-tools'/'35.0.0').is_dir(): raise RuntimeError('SDK is incomplete after installation.')
    return sdk

def ensure_toolchain():
    return java_home(),sdk_root()

def parse_conf(path):
    vals={}
    for raw in path.read_text(encoding='utf-8-sig').splitlines():
        s=raw.strip()
        if not s or s.startswith('#') or '=' not in s: continue
        k,v=s.split('=',1); k=k.strip(); v=v.strip()
        m=re.match(r'''^(?:"(.*)"|'(.*)')(?:\s+#.*)?$''',v)
        if m:
            v=m.group(1) if m.group(1) is not None else m.group(2)
            if m.group(1) is not None:
                try: v=json.loads('"'+v+'"')
                except ValueError: pass
        else: v=re.split(r'\s+#',v,1)[0].strip()
        vals[k]=v
    defaults=parse_conf(ROOT/'default.conf') if path.resolve()!=(ROOT/'default.conf').resolve() else {}
    defaults.update(vals); return defaults

def copy_tree(src,dst):
    if dst.exists(): shutil.rmtree(dst)
    shutil.copytree(src,dst)

def _jesc(v):
    return (v.replace('\\','\\\\').replace('"','\\"')
             .replace('\r','\\r').replace('\n','\\n').replace('\t','\\t'))

def java_literal(v):
    if v in ('true','false') or re.fullmatch(r'\d+',v): return v
    # javac rejects a string constant over 65535 bytes (and folds "a"+"b" back into one), so a
    # long value becomes a runtime join of short pieces.
    if len(v)>15000:
        parts=[v[i:i+8000] for i in range(0,len(v),8000)]
        return 'String.join("", new String[] {'+', '.join('"'+_jesc(x)+'"' for x in parts)+'})'
    return '"'+_jesc(v)+'"'


class ScriptSourceParser(HTMLParser):
    """Collect external script URLs from pasted HTML without executing the markup."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sources=[]
    def handle_starttag(self, tag, attrs):
        if tag.lower() in ('script','iframe'):
            for key, value in attrs:
                if key.lower() == 'src' and value:
                    self.sources.append(value.strip())
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def java_chunk_literal(v):
    return '"'+_jesc(v)+'"'

def is_filter_comment(line):
    """'!' and '# text' are comments; '##sel', '#@#sel' and '#?#sel' are cosmetic filters."""
    s=line.strip()
    if s.startswith('!'): return True
    return s.startswith('#') and not s.startswith(('##','#@#','#?#'))


class _Node:
    def __init__(self,tag,attrs): self.tag=tag; self.attrs=dict((k.lower(),v or '') for k,v in attrs); self.children=[]

class _TreeParser(HTMLParser):
    VOID={'area','base','br','col','embed','hr','img','input','link','meta','source','track','wbr'}
    def __init__(self):
        super().__init__(convert_charrefs=True); self.roots=[]; self.stack=[]
    def _add(self,n):
        (self.stack[-1].children if self.stack else self.roots).append(n)
    def handle_starttag(self,tag,attrs):
        n=_Node(tag.lower(),attrs); self._add(n)
        if tag.lower() not in self.VOID: self.stack.append(n)
    def handle_startendtag(self,tag,attrs): self._add(_Node(tag.lower(),attrs))
    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i].tag==tag.lower(): del self.stack[i:]; break

TRANSIENT_CLASSES = {
    'active', 'show', 'shown', 'open', 'opened', 'is-open', 'is-active',
    'is-visible', 'visible', 'hidden', 'fade', 'in', 'hydrated', 'loaded',
    'mounted', 'ready', 'selected', 'focus', 'focused', 'hover'
}

def _css_ident(v): return re.sub(r'([^\w-])',r'\\\1',v)
def _css_str(v): return v.replace('\\','\\\\').replace('"','\\"')

def _is_dynamic_token(tok):
    if re.search(r'\d{4,}', tok):
        return True
    if re.match(r'^(__clb-|css-[a-z0-9]{5,}|sc-[a-zA-Z0-9]{4,}|jsx-\d+|svelte-[a-z0-9]+|ng-tns-|v-)', tok):
        return True
    return False

def _selector_for(n):
    """Build a resilient CSS selector for a pasted HTML node that survives dynamic IDs,
    runtime state classes, and domain redirects while never matching a bare tag."""
    a=n.attrs; tag=n.tag
    raw_id=a.get('id','').strip()
    if raw_id and not _is_dynamic_token(raw_id):
        return tag+'#'+_css_ident(raw_id)

    all_classes=[c for c in a.get('class','').split() if c]
    stable_classes=[c for c in all_classes if c.lower() not in TRANSIENT_CLASSES and not _is_dynamic_token(c)]
    use_classes=stable_classes if stable_classes else [c for c in all_classes if not _is_dynamic_token(c)]
    sel=tag+''.join('.'+_css_ident(c) for c in use_classes)
    stable=bool(use_classes)

    if raw_id and _is_dynamic_token(raw_id) and not stable:
        m_prefix=re.match(r'^([a-zA-Z_-]+)\d', raw_id)
        if m_prefix and len(m_prefix.group(1)) >= 3:
            sel+='[id^="'+_css_str(m_prefix.group(1))+'"]'
            stable=True

    data_keys=[k for k in a if k.startswith('data-') and re.fullmatch(r'data-[a-z0-9_-]+',k) and not _is_dynamic_token(k)]
    for k in data_keys[:3]:
        val=a.get(k,'').strip()
        if val and len(val)<=60 and not _is_dynamic_token(val):
            sel+='['+k+'="'+_css_str(val)+'"]'
        else:
            sel+='['+k+']'
        stable=True

    for k in ('href','src','data-src'):
        v=a.get(k,'').strip()
        if v and not v.lower().startswith(('javascript:','#','data:')):
            prefix_url=v.split('#')[0].split('?')[0]
            if prefix_url:
                sel+='['+k+'^="'+_css_str(prefix_url)+'"]'
                stable=True

    for k in ('role','aria-label','name','title','alt'):
        v=a.get(k,'').strip()
        if v and len(v)<=80:
            sel+='['+k+'="'+_css_str(v)+'"]'
            stable=True

    return sel if stable else None

def _hide_candidates(n):
    """Candidate selectors for one pasted root node, most specific first (port of the manual
    DOM Block Remover's buildSelectorsFromElement). No bare 'tag' / 'tag.firstClass' fallback:
    the remover runs automatically on every page, so a loose fallback would delete unrelated
    elements wherever the pasted block is absent."""
    a=n.attrs; tag=n.tag; out=[]
    rid=a.get('id','').strip()
    if rid and not _is_dynamic_token(rid):
        out+= [tag+'#'+_css_ident(rid), '#'+_css_ident(rid)]
    allc=[c for c in a.get('class','').split() if c]
    cls=[c for c in allc if c.lower() not in TRANSIENT_CLASSES and not _is_dynamic_token(c)] \
        or [c for c in allc if not _is_dynamic_token(c)]
    if cls:
        j='.'.join(_css_ident(c) for c in cls); out+= [tag+'.'+j, '.'+j]
    for k,v in a.items():
        if k in ('class','id','style') or k.startswith('on') or _is_dynamic_token(k): continue
        if not (k.startswith('data-') or k in ('aria-labelledby','aria-label','role','name')): continue
        if not re.fullmatch(r'[a-z0-9_:.-]+',k): continue
        v=v.strip()
        if v and len(v)<=80 and not _is_dynamic_token(v): out.append(tag+'['+k+'="'+_css_str(v)+'"]')
        elif not v: out.append(tag+'['+k+']')
    for k in ('href','src'):
        v=a.get(k,'').strip()
        if v and not v.lower().startswith(('javascript:','#','data:')):
            base=v.split('#')[0].split('?')[0]
            if base: out.append(tag+'['+k+'^="'+_css_str(base)+'"]')
    seen=set(); res=[]
    for s in out:
        if s not in seen: seen.add(s); res.append(s)
    return res

def build_hide_entries(raw):
    """Pasted outerHTML blocks / CSS selectors -> [[candidate, ...], ...] baked into the page
    script as plain data, so nothing has to be parsed in the page (CSP / Trusted Types safe)."""
    raw=(raw or '').strip()
    if not raw: return []
    entries=[]
    if re.search(r'<[a-zA-Z][^>]*>',raw):
        tp=_TreeParser()
        try: tp.feed(raw)
        except Exception: pass
        for root in tp.roots:
            if root.tag in ('script','style'): continue
            c=_hide_candidates(root)
            if c: entries.append(c)
    else:
        for l in raw.splitlines():
            s=l.strip()
            if not s or s.startswith('//') or s.startswith('!'): continue
            if '##' in s or '#@#' in s or '#?#' in s: continue   # handled by the native engine
            entries.append([re.sub(r':remove\(\)\s*$','',s)])
    return entries

def html_to_filters(html, host=''):
    """Turn pasted outerHTML blocks (or raw CSS selectors) into unscoped CSS + :remove()
    procedural filters so dynamic/re-injected elements are completely deleted from DOM
    even across subdomain or mirror redirects."""
    raw=(html or '').strip()
    if not raw: return []
    if not re.search(r'<[a-zA-Z][^>]*>',raw):
        out=[]
        for l in raw.splitlines():
            s=l.strip()
            if not s or s.startswith('//') or s.startswith('!'): continue
            if '##' in s or '#@#' in s or '#?#' in s:
                out.append(s)
            else:
                out.append('##'+s)
                if ':remove()' not in s and ':style(' not in s:
                    out.append('##'+s+':remove()')
        return out
    tp=_TreeParser()
    try: tp.feed(raw)
    except Exception: pass
    out=[]
    for root in tp.roots:
        sel=None
        own=_selector_for(root)
        if own:
            sel=own
        else:
            queue=[(c,1) for c in root.children]
            while queue:
                n,d=queue.pop(0); s=_selector_for(n)
                if s:
                    sel=s+':upward('+str(d)+')'
                    break
                queue.extend((c,d+1) for c in n.children)
        if sel:
            if ':upward(' not in sel:
                out.append('##'+sel)
            out.append('##'+sel+':remove()')
    return out

def write_custom_content_blocker(java_dir, enabled, hide_raw=''):
    """Bake the page-side blocker script into NativeBlocker.java (a document-start script that
    MainActivity registers with the WebView). The rules themselves are not in it: they live in the
    native FilterEngine (customBlockedUrls) and the script asks for them through the bridge."""
    script=(ROOT/'src'/'blocker.js.tpl').read_text(encoding='utf-8') if (enabled or (hide_raw or '').strip()) else ''
    # "Elements to remove" box -> candidate selectors, baked as plain data; the page re-resolves them
    # against the CURRENT page on every URL change / DOM mutation.
    token='/*__W2A_HIDE__*/[]'
    if script and token not in script: raise RuntimeError('blocker.js.tpl: placeholder __W2A_HIDE__ is missing')
    script=script.replace(token, json.dumps(build_hide_entries(hide_raw), ensure_ascii=True),1)
    chunks=[script[i:i+8000] for i in range(0,len(script),8000)] or ['']
    body=',\n        '.join(java_chunk_literal(c) for c in chunks)
    java=('package com.myexample.webtoapk;\n\n'
          '/* Generated by native_build.py from src/blocker.js.tpl. */\n'
          'final class NativeBlocker {\n'
          '    private NativeBlocker() { }\n'
          '    private static final String[] PARTS = {\n        '+body+'\n    };\n'
          '    static final String SCRIPT = String.join("", PARTS);\n'
          '    static boolean enabled() { return !SCRIPT.isEmpty(); }\n'
          '}\n')
    (java_dir/'NativeBlocker.java').write_text(java, encoding='utf-8')

def apply_config(conf):
    cfg=Path(conf); cfg=cfg if cfg.is_absolute() else (ROOT/cfg)
    if not cfg.is_file(): raise RuntimeError(f'Config file not found: {cfg}')
    c=parse_conf(cfg); appid=c.get('id','myexample')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*',appid): raise RuntimeError('Invalid app ID')
    # A pasted HTML ad/embed block may contain a remote script src. Block that network URL
    # natively as well as removing its containing DOM node, so hiding the element does not
    # leave the embedded ad script free to load.
    custom_urls=[line.strip() for line in c.get('customBlockedUrls','').splitlines()
                 if line.strip() and not is_filter_comment(line)]
    src_parser=ScriptSourceParser()
    try: src_parser.feed(c.get('customHideHtml',''))
    except Exception: pass
    base=c.get('mainURL','').strip()
    for src in src_parser.sources:
        resolved=urljoin(base,src)
        if resolved and resolved not in custom_urls:
            custom_urls.append(resolved)
        stripped=re.sub(r'^https?:','',resolved).lstrip('/') if resolved else ''
        if stripped:
            abp_rule='||'+stripped.split('#')[0].split('?')[0]
            if abp_rule not in custom_urls:
                custom_urls.append(abp_rule)
    from urllib.parse import urlsplit
    for line in html_to_filters(c.get('customHideHtml',''), urlsplit(base).hostname):
        if line not in custom_urls: custom_urls.append(line)
    c['customBlockedUrls']='\n'.join(custom_urls)
    shutil.rmtree(ROOT/'app',ignore_errors=True); (ROOT/'app'/'src'/'main').mkdir(parents=True)
    shutil.copy2(ROOT/'src'/'build.gradle',ROOT/'app'/'build.gradle'); shutil.copy2(ROOT/'src'/'proguard-rules.pro',ROOT/'app'/'proguard-rules.pro')
    copy_tree(ROOT/'src'/'res',ROOT/'app'/'src'/'main'/'res')
    copy_tree(ROOT/'src'/'java',ROOT/'app'/'src'/'main'/'java'/ 'com'/'myexample'/'webtoapk')
    shutil.copy2(ROOT/'src'/'AndroidManifest.xml',ROOT/'app'/'src'/'main'/'AndroidManifest.xml')
    shutil.copytree(ROOT/'src'/'assets',ROOT/'app'/'src'/'main'/'assets',dirs_exist_ok=True)
    write_custom_content_blocker(ROOT/'app'/'src'/'main'/'java'/'com'/'myexample'/'webtoapk',bool(custom_urls) or c.get('adBlockEnabled','true')=='true', c.get('customHideHtml',''))
    jfile=ROOT/'app'/'src'/'main'/'java'/'com'/'myexample'/'webtoapk'/'MainActivity.java'
    src=jfile.read_text(encoding='utf-8'); start=src.index('// <webtoapk:config>'); end=src.index('// </webtoapk:config>')
    block=src[start:end]
    for key,val in c.items():
        if key in ('id','name','versionCode','versionName','deeplink','trustUserCA','ca','icon','scripts','site','customHideHtml'): continue
        pat=r'(^\s*[^\s]+\s+'+re.escape(key)+r'\s*=\s*)[^;]*;'
        block2,n=re.subn(pat,lambda m:m.group(1)+java_literal(val)+';',block,count=1,flags=re.M)
        if n: block=block2
    jfile.write_text(src[:start]+block+src[end:],encoding='utf-8')
    # App label
    name=xmlutils.escape(c.get('name','My App Name'))
    (ROOT/'app'/'src'/'main'/'res'/'values'/'app_name.xml').write_text(f'<resources><string name="app_name">{name}</string></resources>\n',encoding='utf-8')
    icon=c.get('icon','')
    if icon:
        p=(cfg.parent/icon).resolve()
        if not p.is_file() or p.read_bytes()[:8]!=b'\x89PNG\r\n\x1a\n': raise RuntimeError(f'Invalid PNG icon: {p}')
        shutil.copy2(p,ROOT/'app'/'src'/'main'/'res'/'mipmap'/'ic_launcher.png')
    # permissions
    manifest=ROOT/'app'/'src'/'main'/'AndroidManifest.xml'; text=manifest.read_text(encoding='utf-8')
    perms={'geolocationEnabled':['ACCESS_FINE_LOCATION','ACCESS_COARSE_LOCATION'],'cameraEnabled':['CAMERA'],'microphoneEnabled':['RECORD_AUDIO','MODIFY_AUDIO_SETTINGS']}
    for key,names in perms.items():
        if c.get(key)=='true':
            for nm in names:
                tag=f'<uses-permission android:name="android.permission.{nm}" />'
                if nm not in text: text=text.replace('<manifest ', '<manifest ',1).replace('>','>\n    '+tag,1)
    if c.get('customDnsEnabled')=='true':
        dns=(c.get('customDns') or 'cloudflare').strip()
        if not (re.fullmatch(r'[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?',dns) or ((dns.startswith('https://') or dns.startswith('tls://')) and not any(ch.isspace() or ch in '"\'\\' for ch in dns))): raise RuntimeError('Custom DNS must be a preset, a hostname (e.g. dns.google), or an https:// DoH URL')
    if c.get('deeplink','').strip():
        hosts=c['deeplink'].split()
        if any(not re.fullmatch(r'(?:\*\.)?[A-Za-z0-9][A-Za-z0-9.-]*',h) for h in hosts): raise RuntimeError('Invalid deeplink host format')
        filt='''            <intent-filter>\n                <action android:name="android.intent.action.VIEW" />\n                <category android:name="android.intent.category.DEFAULT" />\n                <category android:name="android.intent.category.BROWSABLE" />\n                <data android:scheme="http" />\n                <data android:scheme="https" />\n'''+''.join(f'                <data android:host="{h}" />\n' for h in hosts)+'''            </intent-filter>\n'''
        text=text.replace('</intent-filter>', '</intent-filter>\n'+filt,1)
    manifest.write_text(text,encoding='utf-8')
    # Userscripts
    sd=ROOT/'app'/'src'/'main'/'assets'/'userscripts'; sd.mkdir(exist_ok=True)
    for pat in c.get('scripts','').split():
        for f in glob.glob(str(cfg.parent/pat)):
            if not Path(f).is_file(): continue
            shutil.copy2(f,sd/Path(f).name)
    # Local website
    if c.get('site','').strip():
        site=(cfg.parent/c['site']).resolve()
        if not (site/'index.html').is_file(): raise RuntimeError('The site folder must contain index.html')
        copy_tree(site,ROOT/'app'/'src'/'main'/'assets'/'site')
    # Certificates
    if c.get('ca','').strip():
        nsc=ROOT/'app'/'src'/'main'/'res'/'xml'/'network_security_config.xml'; ns=nsc.read_text(encoding='utf-8')
        raw=ROOT/'app'/'src'/'main'/'res'/'raw'
        for pat in c['ca'].split():
            matches=glob.glob(str(cfg.parent/pat))
            if not matches: raise RuntimeError(f'CA not found: {pat}')
            for f in matches:
                nm=Path(f).stem
                if not re.fullmatch('[a-z][a-z0-9_]*',nm): raise RuntimeError('CA name must be lowercase letters, digits or underscores')
                raw.mkdir(exist_ok=True); shutil.copy2(f,raw/(nm+'.pem'))
                ns=ns.replace('<certificates src="system" />',f'<certificates src="system" />\n        <certificates src="@raw/{nm}" />',1)
        nsc.write_text(ns,encoding='utf-8')
    if c.get('trustUserCA')=='true':
        nsc=ROOT/'app'/'src'/'main'/'res'/'xml'/'network_security_config.xml'; ns=nsc.read_text(encoding='utf-8').replace('<certificates src="system" />','<certificates src="system" />\n        <certificates src="user" />',1); nsc.write_text(ns,encoding='utf-8')
    vcode=c.get('versionCode','1'); vname=c.get('versionName','1.0')
    if not vcode.isdigit(): raise RuntimeError('versionCode must be a number')
    escaped=vname.replace('\\','\\\\').replace("'","\\'")
    (ROOT/'config.gradle').write_text(f"ext.appId = 'com.{appid}.webtoapk'\next.appVersionCode = {vcode}\next.appVersionName = '{escaped}'\n",encoding='utf-8')
    return appid

def build(conf=None):
    prepare_workspace()
    jh,sdk=ensure_toolchain(); env=os.environ.copy(); env.update({'JAVA_HOME':str(jh),'ANDROID_HOME':str(sdk),'ANDROID_SDK_ROOT':str(sdk),'PATH':str(jh/'bin')+os.pathsep+os.environ.get('PATH',''),'GRADLE_USER_HOME':str(ROOT/'.gradle-cache')})
    if conf: appid=apply_config(conf)
    else:
        m=re.search(r"com\.([A-Za-z][A-Za-z0-9_]*)\.webtoapk",(ROOT/'config.gradle').read_text()); appid=m.group(1) if m else 'myexample'
    key=ROOT/'my-release-key.jks'
    if not key.exists(): run([jh/'bin'/'keytool.exe','-genkey','-v','-keystore',key,'-keyalg','RSA','-keysize','2048','-validity','10000','-alias','my','-storepass','123456','-keypass','123456','-dname','CN=Developer, OU=Organization, O=Company, L=City, S=State, C=US'],env)
    wrapper=ROOT/'gradle'/'wrapper'/'gradle-wrapper.jar'
    run([jh/'bin'/'java.exe','-classpath',wrapper,'org.gradle.wrapper.GradleWrapperMain','assembleRelease','--no-daemon','--quiet'],env)
    src=ROOT/'app'/'build'/'outputs'/'apk'/'release'/'app-release.apk'; outdir=OUTPUT; outdir.mkdir(exist_ok=True); dst=outdir/(appid+'.apk')
    if not src.is_file(): raise RuntimeError('Output APK not found')
    shutil.copy2(src,dst); log(f'BUILD SUCCESSFUL: {dst.name} ({dst.stat().st_size:,} bytes)')
    return dst.name

def clean():
    prepare_workspace()
    for p in [ROOT/'app',ROOT/'build',ROOT/'config.gradle',ROOT/'.gradle-cache']:
        if p.is_dir(): shutil.rmtree(p,ignore_errors=True)
        elif p.exists(): p.unlink()
    log('Clean complete')

if __name__=='__main__':
    try:
        if len(sys.argv)>1 and sys.argv[1]=='clean': clean()
        elif len(sys.argv)>1 and sys.argv[1]=='setup': ensure_toolchain(); log('Toolchain ready.')
        else: build(sys.argv[1] if len(sys.argv)>1 else None)
    except Exception as e: log('ERROR: '+str(e)); sys.exit(1)
