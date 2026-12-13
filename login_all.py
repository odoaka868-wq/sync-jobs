# -*- coding: utf-8 -*-
"""
login_all.py — 巡回用Chromeの「既に開かれているログインタブ」に、
順番どおりにIDと統一パスワードを入力するプログラム (最終版)

設計の要点:
  - タブと会社の対応は「タブの並び順」では取らない (CDPの列挙順は
    画面の並びと一致せず、2026-12-03に誤対応事故が起きたため)。
    companies.json の match (URLに含まれる会社固有の断片、例: sei_28、
    ted-recruit.snar.jp) でタブを一意に特定する。match が無い会社は
    login_url の識別部分で代用するが、どちらも無ければ実行しない。
    パスワードは全社統一なので、パスワード自体の照合はしない。
  - 新規タブは作らない。対象は起動中の巡回用Chrome (CDP 9222) の
    既存タブだけ。巡回用Chromeが無ければ、勝手に別ブラウザを起動せず
    中止する (--launch を付けた場合のみ従来どおり新規起動する)。
  - 誤爆防止が最優先。入力を始める前に必ず事前チェック (プリフライト)
    を行い、条件が1つでも合わなければ「何も入力せず」中止する:
      1. パスワード欄のあるタブの数が、対象会社の数と一致すること
      2. 各候補タブが https であること
      3. 各候補タブが、企業と無関係な大手ログイン画面ではないこと (除外リスト)
      4. パスワード欄と同じフォーム内にID入力欄があること
         (検索ボックス等への誤入力を防ぐ)
  - 実行のたびに、パスワード欄のあるタブ (ログイン画面) を全部閉じてから
    対象会社のタブを開き直す (2026-12-13 本人指示「タブ溜まったら全て
    消して作り直す」。--no-purge で無効化できる)。ログイン済みの
    マイページ等、パスワード欄のないタブには触らない。
  - 1社につき送信は1回だけ。再試行しない (失敗の連打によるロック防止)。
  - パスワードは password.txt から読むだけで、表示・ログ出力は一切しない。
    ログには会社名・タブ番号・結果だけを書く。

使い方:
  python login_all.py                … IDが設定済みの全社を対象にする
  python login_all.py JX金属 信越化学 … 指定した会社だけを対象にする
                                        (既にログイン済みの会社を除くときに使う)
  対象の順番は引数の順ではなく companies.json の順で固定される。

事前準備 (pc1で1回だけ):
  pip install playwright
  start_patrol_chrome.ps1 で巡回用Chromeを起動し、対象会社の
  ログインタブを companies.json の順に開いておくこと。
  関係ないタブ (パスワード欄のあるもの) は閉じておくこと。
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = Path(__file__).parent
PROFILE_DIR = BASE / "chrome-profile"
LOG_FILE = BASE / "login_log.txt"
LOCK_FILE = BASE / "login_all.lock"
CDP_URL = "http://127.0.0.1:9222"

# 企業マイページではない大手ログイン画面 (ここには絶対に入力しない)
DENY_HOSTS = (
    "accounts.google.com", "login.microsoftonline.com",
    "login.live.com", "appleid.apple.com", "www.amazon.co.jp",
    "login.yahoo.co.jp", "member.rakuten.co.jp", "nid.naver.com",
    "www.facebook.com", "twitter.com", "x.com", "www.instagram.com",
    "github.com", "login.salesforce.com",
)

ID_HINT_SELECTORS = [
    "input[type='email']",
    "input[name*='id' i]", "input[name*='user' i]",
    "input[name*='account' i]", "input[name*='login' i]",
    "input[name*='mail' i]", "input[id*='id' i]",
    "input[id*='user' i]", "input[id*='login' i]",
    "input[autocomplete='username']",
    "input[type='text']",
]

SUBMIT_SELECTORS = [
    "button[type='submit']", "input[type='submit']",
    "button:has-text('ログイン')", "a:has-text('ログイン')",
    "button:has-text('Login')", "button:has-text('LOG IN')",
]


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def host_of(url: str) -> str:
    return url.split("/")[2] if url.count("/") >= 2 else ""


def first_visible(scope, selectors):
    for sel in selectors:
        loc = scope.locator(sel).first
        try:
            if loc.count() > 0 and loc.is_visible():
                return loc
        except Exception:
            continue
    return None


def find_login_form(page, wait_sec: float):
    """ページ (iframe含む) から「パスワード欄＋同じフォーム内にID欄」を探す。
    見つからなければ None。wait_sec 秒までポーリングする。"""
    deadline = time.time() + wait_sec
    while True:
        for frame in page.frames:
            try:
                pw = first_visible(frame, ["input[type='password']"])
                if pw is None:
                    continue
                # パスワード欄を含むフォームを優先し、その中だけを対象にする
                form = frame.locator(
                    "form:has(input[type='password'])").first
                if form.count() > 0:
                    id_box = first_visible(form, ID_HINT_SELECTORS)
                    if id_box is not None:
                        return {"frame": frame, "scope": form,
                                "pw": pw, "id": id_box}
                # フォーム要素がないJS画面: ページ全体から探す
                id_box = first_visible(frame, ID_HINT_SELECTORS)
                if id_box is not None:
                    return {"frame": frame, "scope": frame,
                            "pw": pw, "id": id_box}
            except Exception:
                continue
        if time.time() >= deadline:
            return None
        time.sleep(0.5)


def fill_and_verify(loc, value: str) -> bool:
    """入力し、値が入ったか確認する。React等の制御下入力には
    1文字ずつ打つ方式に切り替える。"""
    try:
        loc.fill(value)
        if loc.input_value() == value:
            return True
        loc.click()
        loc.press("Control+a")
        loc.press_sequentially(value, delay=30)
        return loc.input_value() == value
    except Exception:
        return False


REJECT_WORDS = ("正しくありません", "一致しません", "ログインできません",
                "誤りがあります", "エラーが発生", "無効です")


def do_login(page, found, user_id: str, password: str) -> str:
    scope, pw = found["scope"], found["pw"]
    if not fill_and_verify(found["id"], user_id):
        return "fail (IDが入力できなかった)"
    if not fill_and_verify(pw, password):
        return "fail (パスワードが入力できなかった)"

    def attempt(label, fn):
        """送信を1方式試す。戻り値: 'gone' 送信成功 / 'rejected' 送信されたが
        拒否された (エラー文言あり) / 'stuck' 送信自体が効いていない。"""
        try:
            fn()
        except Exception:
            return "stuck"
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        page.wait_for_timeout(800)
        if find_login_form(page, wait_sec=2) is None:
            log(f"    送信[{label}]: 成功")
            return "gone"
        try:
            text = page.locator("body").inner_text(timeout=3000)
        except Exception:
            text = ""
        if any(w in text for w in REJECT_WORDS):
            log(f"    送信[{label}]: 送信されたが拒否 (エラー文言あり)")
            return "rejected"
        log(f"    送信[{label}]: 画面のまま (送信が効いていない)")
        return "stuck"

    def result_of(status):
        if status == "gone":
            return f"ok (遷移先: {page.url})"
        if status == "rejected":
            return "fail (送信されたが拒否された。ID/パスワード違いの可能性)"
        return None

    # 戦略1: ボタンの通常クリック
    btn = first_visible(scope, SUBMIT_SELECTORS)
    if btn is not None:
        r = result_of(attempt("ボタンクリック", btn.click))
        if r:
            return r
    # 戦略2: パスワード欄で Enter
    r = result_of(attempt("Enterキー", lambda: pw.press("Enter")))
    if r:
        return r

    # 戦略3: フォームの requestSubmit() (submit ハンドラも発火する)
    def _request_submit():
        pw.evaluate("""el => {
            const f = el.closest('form');
            if (!f) throw new Error('no form');
            if (f.requestSubmit) f.requestSubmit(); else f.submit();
        }""")

    r = result_of(attempt("requestSubmit", _request_submit))
    if r:
        return r

    # 戦略4: 「ログイン」と書かれた要素を JS で直接クリック (a タグ等)
    def _js_click():
        pw.evaluate("""el => {
            const cands = el.ownerDocument.querySelectorAll(
                'a, button, input[type=button], input[type=image], [onclick]');
            for (const c of cands) {
                const t = (c.textContent || c.value || c.alt || '').trim();
                if (t.includes('ログイン') && c.offsetParent !== null) {
                    c.click();
                    return;
                }
            }
            throw new Error('no login element');
        }""")

    r = result_of(attempt("JSクリック", _js_click))
    if r:
        return r

    # 全方式が効かなかった場合の診断情報 (画面の文言とボタン候補のHTML)
    try:
        text = page.locator("body").inner_text(timeout=3000)
        text = " ".join(text.split())[:200]
    except Exception:
        text = "(本文取得不可)"
    try:
        html = pw.evaluate("""el => {
            const out = [];
            const cands = el.ownerDocument.querySelectorAll(
                'a, button, input[type=submit], input[type=image], input[type=button]');
            for (const c of cands) {
                if (out.length < 3) out.push(c.outerHTML.slice(0, 160));
            }
            return out.join(' | ');
        }""")
    except Exception:
        html = "(ボタン情報取得不可)"
    return f"fail (全送信方式が効かず。画面: {text} / ボタン候補: {html})"


def company_for_url(url, targets):
    """URLがどの対象会社のものか、match / login_url の識別部分で判定する。"""
    for company in targets:
        match = company.get("match", "")
        if match and match in url:
            return company
        if company.get("login_url"):
            key = company["login_url"].split("/login")[0]
            if url.startswith(key):
                return company
    return None


def cleanup_tabs(context, targets):
    """前回の残タブを片付ける (プリフライトの前に実行)。
    閉じるのは対象会社に関係する古いタブだけ。他のタブには触らない。
      - エラー画面 (lib/error.aspx) と前回のメール認証画面 (tfaMailLogin)
      - 同じ会社のログインタブが複数ある場合は1枚を残して他を閉じる
      - ログインタブがある会社で、強制ログアウト画面に留まっているタブ
    閉じたタブは全部ログに残す。"""
    pages = [p for p in context.pages
             if p.url.startswith(("http://", "https://"))]
    # まず各タブがログイン候補かどうかを調べる
    info = []
    for page in pages:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        found = find_login_form(page, wait_sec=2)
        info.append((page, found))
    # エラー画面・前回の認証画面を閉じる
    alive = []
    for page, found in info:
        if "/lib/error.aspx" in page.url or "tfaMailLogin" in page.url:
            log(f"  掃除: 古いタブを閉じた {page.url}")
            try:
                page.close()
            except Exception:
                pass
            continue
        alive.append((page, found))
    # 会社ごとにログイン候補を数え、重複を閉じる
    by_company = {}
    for page, found in alive:
        if found is None:
            continue
        company = company_for_url(page.url, targets)
        if company is not None:
            by_company.setdefault(company["name"], []).append(page)
    dup_close = set()
    for name, plist in by_company.items():
        for extra in plist[1:]:
            log(f"  掃除: {name} の重複ログインタブを閉じた {extra.url}")
            dup_close.add(id(extra))
            try:
                extra.close()
            except Exception:
                pass
    # ログインタブがある会社で、強制ログアウト画面に残っているタブを閉じる
    for page, found in alive:
        if found is not None or id(page) in dup_close:
            continue
        company = company_for_url(page.url, targets)
        if company is None or company["name"] not in by_company:
            continue
        try:
            text = page.locator("body").inner_text(timeout=3000)
        except Exception:
            continue
        if "強制ログアウト" in text or "ログアウトしました" in text:
            log(f"  掃除: {company['name']} のログアウト画面タブを閉じた {page.url}")
            try:
                page.close()
            except Exception:
                pass


def purge_all_login_tabs(context):
    """ログイン画面のタブを全部閉じる (2026-12-13 本人指示の作り直し方式)。
    閉じるのはパスワード欄のあるタブだけ。ログイン済みのマイページ等、
    パスワード欄のないタブには触らない。閉じた後は
    open_missing_login_tabs が対象会社のログインタブを login_url から
    開き直すので、溜まったタブがプリフライトを止めることがなくなる。
    閉じたタブは全部ログに残す。"""
    pages = [p for p in context.pages
             if p.url.startswith(("http://", "https://"))]
    closed = 0
    for page in pages:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        if find_login_form(page, wait_sec=2) is None:
            continue
        log(f"  全消し: ログインタブを閉じた {page.url}")
        try:
            page.close()
            closed += 1
        except Exception:
            pass
    log(f"  全消し完了: {closed} 件のログインタブを閉じた")


TFA_FILE = BASE / "tfa_code.txt"
TFA_WAIT_SEC = 180


def wait_for_code(company) -> str:
    """受け口経由で Muse から届く6桁コードを待つ。
    tfa_code.txt の形式は1行に 'match|code|epoch' 。見つけたら
    その行を消して (1回使い切り) コードを返す。"""
    key = company.get("match", "") or company["name"]
    deadline = time.time() + TFA_WAIT_SEC
    while time.time() < deadline:
        try:
            lines = TFA_FILE.read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            lines = []
        for i, ln in enumerate(lines):
            parts = ln.strip().split("|")
            if len(parts) != 3 or parts[0] != key:
                continue
            code, at = parts[1], int(parts[2])
            if time.time() - at > 300:
                continue
            del lines[i]
            TFA_FILE.write_text("\n".join(lines), encoding="utf-8")
            return code
        time.sleep(5)
    return ""


def find_code_input(page):
    """2FA画面のコード入力欄を探す。6つの1桁欄にも対応する。"""
    for frame in page.frames:
        try:
            boxes = []
            loc = frame.locator(
                "input[type='text'], input[type='number'], "
                "input[type='tel'], input[inputmode='numeric']")
            for i in range(loc.count()):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        boxes.append(el)
                except Exception:
                    continue
            singles = [b for b in boxes
                       if (b.get_attribute("maxlength") or "") == "1"]
            if len(singles) >= 6:
                return ("multi", singles[:6])
            named = first_visible(frame, [
                "input[name*='code' i]", "input[name*='auth' i]",
                "input[name*='tfa' i]", "input[name*='otp' i]",
                "input[id*='code' i]", "input[id*='auth' i]",
                "input[id*='tfa' i]", "input[id*='otp' i]",
            ])
            if named is not None:
                return ("single", named)
            if len(boxes) == 1:
                return ("single", boxes[0])
        except Exception:
            continue
    return (None, None)


def do_tfa(page, company) -> str:
    """tfaMailLogin (6桁コード入力型) の2段階認証を処理する。
    コードは受け口経由で Muse から届く。コード自体はログに残さない。"""
    log(f"{company['name']}: 2FA待ち (コード受付中、最大{TFA_WAIT_SEC}秒)")
    code = wait_for_code(company)
    if not code:
        return "2FAタイムアウト (コードが届かなかったためスキップ)"
    kind, target = find_code_input(page)
    if kind is None:
        return "fail (2FAのコード入力欄が見つからない)"
    try:
        if kind == "multi":
            target[0].click()
            target[0].press_sequentially(code, delay=60)
        else:
            if not fill_and_verify(target, code):
                return "fail (2FAコードが入力できなかった)"
        btn = first_visible(page, SUBMIT_SELECTORS + [
            "button:has-text('認証')", "button:has-text('確認')",
            "button:has-text('送信')",
        ])
        if btn is not None:
            btn.click()
        else:
            (target[0] if kind == "multi" else target).press("Enter")
    except Exception as e:
        return f"fail (2FA送信で例外: {type(e).__name__})"
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(1000)
    if "tfaMailLogin" in page.url:
        return "fail (2FA後も認証画面のまま。コード違いか期限切れの可能性)"
    return f"ok (2FA完了: {page.url})"


def preflight(context, targets):
    """入力前の安全チェック。対応付けはタブの並び順ではなく、
    companies.json の match (URLに含まれる会社固有の断片) で行う。
    (2026-12-03の誤対応事故を受けた方式変更: CDPのタブ列挙順は
    画面の並び順と一致するとは限らず、順番依存は事故のもとだった)
    戻り値: [(company, page, found), ...] (companies.json の順)。
    条件を満たさなければ理由をログに残して None を返す。"""
    candidates = []
    tab_no = 0
    for page in context.pages:
        if not page.url.startswith(("http://", "https://")):
            continue
        tab_no += 1
        try:
            page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        found = find_login_form(page, wait_sec=5)
        if found is None:
            log(f"  タブ{tab_no}: パスワード欄なし (対象外) {page.url}")
            continue
        log(f"  タブ{tab_no}: ログイン候補 {page.url}")
        candidates.append((tab_no, page, found))
    # 会社ごとに、match で一意に決まる候補を探す
    pairs = []
    used = set()
    for company in targets:
        match = company.get("match", "")
        key = ""
        if not match and company.get("login_url"):
            key = company["login_url"].split("/login")[0]
        if not match and not key:
            log(f"中止: {company['name']} に match も login_url も登録がない。"
                "照合できないため実行できない。何も入力していない。")
            return None
        hits = []
        for idx, (_no, page, _f) in enumerate(candidates):
            if idx in used:
                continue
            if (match and match in page.url) or (key and page.url.startswith(key)):
                hits.append(idx)
        if len(hits) != 1:
            log(f"中止: {company['name']} に対応するログインタブが "
                f"{len(hits)} 件 (1件でなければならない)。"
                f"match='{match}'。何も入力していない。")
            return None
        used.add(hits[0])
        no, page, found = candidates[hits[0]]
        pairs.append((company, no, page, found))
    # 対象外のログインタブが残っていたら中止 (誤爆防止)
    if len(used) != len(candidates):
        rest = [candidates[i][1].url for i in range(len(candidates)) if i not in used]
        log(f"中止: どの会社にも対応しないログインタブが残っている: {rest}。"
            "対象外の会社のログイン画面が開いていないか確認すること。何も入力していない。")
        return None
    # 送信先の安全チェック
    for company, no, page, _f in pairs:
        host = host_of(page.url)
        if not page.url.startswith("https://"):
            log(f"中止: タブ{no} ({company['name']}) が https ではない: {page.url}。何も入力していない。")
            return None
        if any(host == d or host.endswith("." + d) for d in DENY_HOSTS):
            log(f"中止: タブ{no} ({company['name']}) は企業と無関係なログイン画面 ({host})。何も入力していない。")
            return None
        log(f"  対応: タブ{no} → {company['name']} ({page.url})")
    return [(company, page, found) for company, _no, page, found in pairs]


def acquire_lock() -> bool:
    if LOCK_FILE.exists():
        age = time.time() - LOCK_FILE.stat().st_mtime
        if age < 600:
            log("中止: 別の実行が進行中 (ロックあり)。二重実行はしない。")
            return False
        LOCK_FILE.unlink()
    LOCK_FILE.write_text(str(datetime.now()), encoding="utf-8")
    return True


CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]


def launch_patrol_chrome() -> bool:
    """巡回用Chromeが落ちていたら、専用プロファイルで起動する。
    start_patrol_chrome.ps1 と同じ起動方法 (CDP 9222)。"""
    exe = next((c for c in CHROME_CANDIDATES if os.path.exists(c)), None)
    if exe is None:
        log("fail: chrome.exe が見つからない")
        return False
    PROFILE_DIR.mkdir(exist_ok=True)
    subprocess.Popen([
        exe,
        "--remote-debugging-port=9222",
        f"--user-data-dir={PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "about:blank",
    ])
    log("巡回用Chromeを起動した")
    return True


def open_missing_login_tabs(context, targets):
    """対象会社のタブが1枚も無ければ login_url でログインタブを開く。
    既にマイページにいる会社はログイン済みとして対象から外す。
    戻り値はログイン処理を続ける対象リスト。"""
    remaining = []
    for company in targets:
        match = company.get("match", "")
        urls = []
        for page in context.pages:
            try:
                urls.append(page.url)
            except Exception:
                continue
        hit = [u for u in urls if match and match in u]
        if any("mypage" in u and "login" not in u for u in hit):
            log(f"{company['name']}: 既にログイン済みのタブがあるため対象外")
            continue
        remaining.append(company)
        if not hit:
            try:
                page = context.new_page()
                page.goto(company["login_url"],
                          wait_until="domcontentloaded", timeout=30000)
                log(f"{company['name']}: ログインタブを開いた")
            except Exception as e:
                log(f"{company['name']}: ログインタブを開けなかった "
                    f"({type(e).__name__})")
    return remaining


def main() -> int:
    if not acquire_lock():
        return 1
    try:
        pw_file = BASE / "password.txt"
        if not pw_file.exists():
            log("中止: password.txt がない (pc1上で作成すること)")
            return 1
        password = pw_file.read_text(encoding="utf-8-sig").strip()
        if not password:
            log("中止: password.txt が空")
            return 1
        companies = json.loads(
            (BASE / "companies.json").read_text(encoding="utf-8-sig"))
        named = [a for a in sys.argv[1:] if not a.startswith("--")]
        targets = [c for c in companies if c.get("id")]
        if named:
            # 指定は会社名でも match でもよい。受け口 (PowerShell/cmd) 経由では
            # 日本語の社名が文字化けするため、通常は match (ASCII) で指定する。
            known = {c["name"] for c in targets} | {c.get("match", "") for c in targets}
            unknown = [n for n in named if n not in known]
            if unknown:
                log(f"中止: companies.json にID付きで存在しない指定: {unknown}")
                return 1
            targets = [c for c in targets
                       if c["name"] in named or c.get("match", "") in named]
        if not targets:
            log("中止: 対象会社がない (companies.json にID未設定)")
            return 1
        allow_launch = "--launch" in sys.argv

        with sync_playwright() as p:
            browser = None
            try:
                browser = p.chromium.connect_over_cdp(CDP_URL, timeout=3000)
            except Exception:
                browser = None
            if browser is None:
                # 巡回用Chrome自体は自動で起こす (別ブラウザは起動しない)
                log("巡回用Chromeに接続できないため起動を試みる")
                if launch_patrol_chrome():
                    for _ in range(15):
                        time.sleep(2)
                        try:
                            browser = p.chromium.connect_over_cdp(
                                CDP_URL, timeout=3000)
                            break
                        except Exception:
                            continue
            if browser is None and not allow_launch:
                log("中止: 巡回用Chrome (CDP 9222) に接続できない")
                return 1
            if browser is not None:
                context = browser.contexts[0]
                log(f"巡回用Chromeに接続。対象 {len(targets)} 社: "
                    + "、".join(c["name"] for c in targets))
                if "--no-purge" not in sys.argv:
                    log("ログインタブの全消しを開始 (溜まったタブの作り直し)")
                    purge_all_login_tabs(context)
                targets = open_missing_login_tabs(context, targets)
                if not targets:
                    log("全社ログイン済みのため、実行する対象がない")
                    browser.close()
                    return 0
                if "--no-cleanup" not in sys.argv:
                    log("前回の残タブの掃除を開始")
                    cleanup_tabs(context, targets)
                log("プリフライト開始")
                pairs = preflight(context, targets)
                if pairs is None:
                    browser.close()
                    return 1
                for company, page, found in pairs:
                    try:
                        # 入力直前に再読み込みする。ログイン画面を開いてから
                        # 時間がたつと確認用トークンが期限切れになり、
                        # 正しいID・パスワードでも弾かれるため (2026-12-06
                        # の大量失敗の主因。Claudeの修正を取り込み)。
                        try:
                            page.reload(wait_until="domcontentloaded",
                                        timeout=30000)
                            page.wait_for_timeout(800)
                        except Exception:
                            pass
                        found = find_login_form(page, wait_sec=5)
                        if found is None:
                            log(f"{company['name']}: skip "
                                "(再読み込み後にログイン画面ではない。"
                                "ログイン済みの可能性)")
                            continue
                        result = do_login(page, found, company["id"], password)
                        if "tfaMailLogin" in page.url:
                            log(f"{company['name']}: ID・パスワード通過")
                            result = do_tfa(page, company)
                    except Exception as e:
                        result = f"fail (例外: {type(e).__name__}: {e})"
                    log(f"{company['name']}: {result}")
                    time.sleep(2)
                log("全件終了 (ブラウザは閉じていない。巡回はこのChromeで)")
                browser.close()  # 接続を切るだけ。本体は終了しない
            else:
                log("(--launch指定) 専用プロファイルで新規起動。"
                    "この方式ではタブは新規作成される")
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(PROFILE_DIR), channel="chrome",
                    headless=False,
                    args=["--start-minimized",
                          "--disable-blink-features=AutomationControlled"])
                for company in targets:
                    page = context.new_page()
                    try:
                        page.goto(company.get("login_url", ""),
                                  wait_until="domcontentloaded", timeout=30000)
                        found = find_login_form(page, wait_sec=10)
                        result = ("fail (ログイン画面が見つからない)"
                                  if found is None else
                                  do_login(page, found, company["id"], password))
                    except Exception as e:
                        result = f"fail (例外: {type(e).__name__}: {e})"
                    log(f"{company['name']}: {result}")
                    time.sleep(2)
                context.close()
        return 0
    finally:
        LOCK_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
