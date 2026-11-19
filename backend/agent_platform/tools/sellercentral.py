"""紫鸟窗口里的 Seller Central：读页面状态、等自动登录、切到目标站点。

只用 ctx.browser / ctx.tool(readonly=...) / ctx.call 操作 runner 已借好的窗口，
不自己开窗、不接管窗口。员工（差评、索赔、FBA）共用这一份登录/切站逻辑。
"""
import asyncio
import json

MARKETS = {
    "ATVPDKIKX0DER": "sellercentral.amazon.com",
    "A2EUQ1WTGCTBG2": "sellercentral.amazon.ca",
    "A1AM78C64UM0Y8": "sellercentral.amazon.com.mx",
    "A1F83G8C2ARO7P": "sellercentral.amazon.co.uk",
    "A1PA6795UKMFR9": "sellercentral.amazon.de",
    "A13V1IB3VIYZZH": "sellercentral.amazon.fr",
    "APJ6JRA9NG5V4": "sellercentral.amazon.it",
    "A1RKKUPIHCS9HS": "sellercentral.amazon.es",
    "A1805IZSGTT6HS": "sellercentral.amazon.nl",
    "A2NODRKZP88ZB9": "sellercentral.amazon.se",
    "A1C3SOZRARQ6R3": "sellercentral.amazon.pl",
    "AMEN7PMS3EDWL": "sellercentral.amazon.com.be",
    "A33AVAJ2PDY3EV": "sellercentral.amazon.com.tr",
    "A2Q3Y263D00KWC": "sellercentral.amazon.com",
    "A1VC38T7YXB528": "sellercentral.amazon.co.jp",
    "A28R8C7NBKEWEA": "sellercentral.amazon.ie",
    "A17E79C6D8DWNP": "sellercentral.amazon.sa",
    "A2VIGQ35RCS4UG": "sellercentral.amazon.ae",
}

MARKET_CODES = {
    "ATVPDKIKX0DER": "US", "A2EUQ1WTGCTBG2": "CA", "A1AM78C64UM0Y8": "MX",
    "A1F83G8C2ARO7P": "UK", "A1PA6795UKMFR9": "DE", "A13V1IB3VIYZZH": "FR",
    "APJ6JRA9NG5V4": "IT", "A1RKKUPIHCS9HS": "ES", "A1805IZSGTT6HS": "NL",
    "A2NODRKZP88ZB9": "SE", "A1C3SOZRARQ6R3": "PL", "AMEN7PMS3EDWL": "BE",
    "A33AVAJ2PDY3EV": "TR", "A2Q3Y263D00KWC": "BR", "A1VC38T7YXB528": "JP",
    "A28R8C7NBKEWEA": "IE", "A17E79C6D8DWNP": "SA", "A2VIGQ35RCS4UG": "AE",
}
CODE_HOSTS = {code: MARKETS[mid] for mid, code in MARKET_CODES.items()}
CODE_IDS = {code: mid for mid, code in MARKET_CODES.items()}

# 页面头部国家标签 → 站点代码；中英文都认。
NAME_CODES = {
    "美国": "US", "united states": "US", "加拿大": "CA", "canada": "CA",
    "墨西哥": "MX", "mexico": "MX", "英国": "UK", "united kingdom": "UK", "great britain": "UK",
    "德国": "DE", "germany": "DE", "法国": "FR", "france": "FR", "意大利": "IT", "italy": "IT",
    "西班牙": "ES", "spain": "ES", "荷兰": "NL", "netherlands": "NL", "瑞典": "SE", "sweden": "SE",
    "波兰": "PL", "poland": "PL", "比利时": "BE", "belgium": "BE", "土耳其": "TR", "turkey": "TR",
    "巴西": "BR", "brazil": "BR", "日本": "JP", "japan": "JP", "爱尔兰": "IE", "ireland": "IE",
    "沙特阿拉伯": "SA", "saudi arabia": "SA", "阿拉伯联合酋长国": "AE", "united arab emirates": "AE",
}


def code_for_country(text):
    return NAME_CODES.get(str(text or "").strip().lower())


def host_for(marketplace_id):
    return MARKETS.get(str(marketplace_id))


def feedback_url(host, mcid=None):
    """差评管理器的地址；站点切换后沿用当前域名，可选带上商户上下文。"""
    if not host:
        return None
    url = f"https://{host}/feedback-manager/index.html"
    if mcid:
        url += f"?mons_sel_dir_mcid={mcid}"
    return url + "#/"


def is_feedback_page(url):
    return "/feedback-manager/" in str(url or "").lower()

STATE_JS = r"""(()=>{
const q=s=>document.querySelector(s);
const href=location.href;
const country=q('.dropdown-account-switcher-header-label-regional');
const visible=country&&country.getClientRects().length>0&&getComputedStyle(country).visibility!=='hidden';
const header=q('.dropdown-account-switcher-header');
const mail=q('#ap_email')||q('#ap_email_login');
const secret=q('#ap_password');
const otp=q('#auth-mfa-otpcode');
const pick=id=>{
 if(q('input#'+id+'[type="submit"]'))return 'input#'+id+'[type="submit"]';
 if(q('#'+id+' input[type="submit"]'))return '#'+id+' input[type="submit"]';
 return q('#'+id)?'#'+id:null;};
const form={email:!!mail,password:!!secret,otp:!!otp,mfa:!!q('#auth-mfa-form'),
 device:!!q('#auth-select-device-form'),captcha:!!q('#captchacharacters, img[src*="captcha"]')};
const title=document.title||'';
const blocked=/Robot Check/i.test(title)?'ROBOT_CHECK':(/Server Busy/i.test(title)?'SERVER_BUSY':null);
let gate='UNKNOWN';
if(blocked)gate='BLOCKED';
else if(form.captcha)gate='CAPTCHA';
else if(form.otp||form.mfa)gate='MFA_REQUIRED';
else if(form.device)gate='MFA_DEVICE_REQUIRED';
else if(form.email)gate='SIGNIN_REQUIRED';
else if(form.password)gate='PASSWORD_REQUIRED';
else if(href.indexOf('/ap/signin')>=0)gate='LOGIN_URL_WITHOUT_FORM';
else if(header)gate='LOGGED_IN';
const groups=Array.from(document.querySelectorAll('div[class*="cvf-account-switcher-account-group-"]'))
 .filter(e=>e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden');
const rowsEls=Array.from(document.querySelectorAll('button.full-page-account-switcher-account-details')).filter(r=>r.getClientRects().length);
const cards=rowsEls.filter(r=>r.querySelector('.full-page-account-switcher-account-expander-icon'));
if(cards.length===1&&!cards[0].id)cards[0].id='platform-account-card';
if(rowsEls.length===1&&!rowsEls[0].id)rowsEls[0].id='platform-account-row';
const accountCard=cards.length===1?'#platform-account-card':null;
const accountRow=rowsEls.length===1?'#platform-account-row':null;
const links=Array.from(document.querySelectorAll('a[href]'));
const signin=links.find(e=>{try{const u=new URL(e.href);return e.getClientRects().length&&u.pathname==='/signin';}catch(x){return false;}})
 || links.find(e=>/^(log\s*in|sign\s*in|登入|登录|登錄|ログイン|anmelden)$/i.test((e.textContent||'').trim())&&e.getClientRects().length);
// 登录后亚马逊偶尔先给“切换账户 / 选取账户”页：卡片上有账号邮箱，点它继续。
const chooser=(()=>{
 const mailRe=/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/;
 const skip=/添加账户|新增帳戶|add account|konto hinzufügen|アカウントを追加|添加帐号/i;
 const nodes=Array.from(document.querySelectorAll('a,button,[role="button"],li,div'))
  .filter(e=>{
   if(!e.getClientRects().length)return false;
   const style=getComputedStyle(e);
   if(style.visibility==='hidden'||style.display==='none')return false;
   const text=(e.innerText||'').trim();
   if(!text||text.length>160||skip.test(text))return false;
   if(e.querySelector('input[type="password"]'))return false;
   return mailRe.test(text);
  });
 if(!nodes.length)return null;
 nodes.sort((a,b)=>(a.innerText||'').length-(b.innerText||'').length);
 const hit=nodes[0];
 // 卡片本身常是容器，真正能点的是里面的 a/button：优先点它。
 const target=hit.querySelector('a,button,[role="button"],input')||hit;
 if(!target.id)target.id='platform-switch-account';
 return '#'+target.id;
})();
const cookie=Array.from(document.querySelectorAll('button, a, input[type="button"]'))
 .find(e=>e.getClientRects().length&&/continue without accepting|accept all cookies|拒绝|接受全部/i.test((e.innerText||e.value||'').trim()));
// 登录按钮：亚马逊新版登录页用的是普通 button / kat-button，不带 continue 或 signInSubmit 的 id。
let nextButton=pick('continue')||pick('signInSubmit');
if(!nextButton){
 const submit=Array.from(document.querySelectorAll('button,input[type="submit"],kat-button,a'))
  .find(e=>e.getClientRects().length&&
   /^(登录|登入|登錄|sign in|signin|anmelden|se connecter|accedi|ログイン|iniciar sesión)$/i.test((e.innerText||e.value||'').trim()));
 if(submit){ if(!submit.id)submit.id='platform-signin-submit'; nextButton='#platform-signin-submit'; }
}
return {gate,blockedBy:blocked,ready:document.readyState,host:location.host,
 countryText:visible?country.innerText.trim():'',loginHref:href,
 signinUrl:signin?signin.href:null,cookieText:cookie?(cookie.innerText||cookie.value||'').trim().slice(0,40):null,
 accountCard,accountRow,accountRows:rowsEls.length,switchAccount:chooser,
 emailFilled:!!(mail&&mail.value),passwordFilled:!!(secret&&secret.value),otpFilled:!!(otp&&otp.value),
 nextButton:nextButton,
 deviceButton:form.device?'#auth-select-device-form input[type="submit"], #auth-select-device-form button':null,
 savedAccount:groups.length===1&&groups[0]&&(groups[0].id='platform-saved-login-account')?'#platform-saved-login-account':null};
})()"""

ENGLISH = {"US": "United States", "CA": "Canada", "MX": "Mexico", "UK": "United Kingdom",           "DE": "Germany", "FR": "France", "IT": "Italy", "ES": "Spain", "NL": "Netherlands",
           "SE": "Sweden", "PL": "Poland", "BE": "Belgium", "TR": "Turkey", "BR": "Brazil",
           "JP": "Japan", "IE": "Ireland", "SA": "Saudi Arabia", "AE": "United Arab Emirates"}
CHINESE = {"US": "美国", "CA": "加拿大", "MX": "墨西哥", "UK": "英国", "DE": "德国", "FR": "法国",
           "IT": "意大利", "ES": "西班牙", "NL": "荷兰", "SE": "瑞典", "PL": "波兰", "BE": "比利时",
           "TR": "土耳其", "BR": "巴西", "JP": "日本", "IE": "爱尔兰", "SA": "沙特阿拉伯",
           "AE": "阿拉伯联合酋长国"}
# 亚马逊页头按账号语言显示站点名：同一个站点可能是简体、繁体或英文，判断时要全认。
# 例：意大利在繁体环境显示为「義大利」。
MARKET_NAMES = {
    "US": ("美国", "美國"), "CA": ("加拿大",), "MX": ("墨西哥",),
    "UK": ("英国", "英國"), "DE": ("德国", "德國"), "FR": ("法国", "法國"),
    "IT": ("意大利", "義大利"), "ES": ("西班牙",), "NL": ("荷兰", "荷蘭"),
    "SE": ("瑞典",), "PL": ("波兰", "波蘭"), "BE": ("比利时", "比利時"),
    "TR": ("土耳其",), "BR": ("巴西",), "JP": ("日本",), "IE": ("爱尔兰", "愛爾蘭"),
    "SA": ("沙特阿拉伯", "沙烏地阿拉伯"), "AE": ("阿拉伯联合酋长国", "阿拉伯聯合大公國"),
    "AU": ("澳大利亚", "澳大利亞"), "IN": ("印度",), "SG": ("新加坡",),
}


def market_names(code):
    """站点的可接受名称：简体、繁体、英文。"""
    return list(MARKET_NAMES.get(code, (CHINESE.get(code, ""),))) + [ENGLISH.get(code, "")]


def name_matches(code, text):
    return any(name and name in str(text or "") for name in market_names(code))


async def read(ctx):
    return await ctx.tool("browser.evaluate", readonly=True, expression=STATE_JS)


async def _click(ctx, selector):
    return await ctx.tool("browser.click", readonly=False, selector=selector)


CLICK_TEXT_JS = r"""(()=>{const labels=__LABELS__.map(l=>l.toLowerCase());
const walk=root=>{const out=[];const visit=r=>{for(const e of r.querySelectorAll('*')){
 const tag=e.tagName,role=e.getAttribute&&e.getAttribute('role');
 const text=(e.innerText||e.value||'').trim().toLowerCase();
 if((/^(BUTTON|A|INPUT)$/.test(tag)||role==='button'||role==='link')&&labels.some(l=>text===l||text.startsWith(l)))out.push(e);
 if(e.shadowRoot)visit(e.shadowRoot);}};visit(root);return out;};
const hit=walk(document).find(e=>e.getClientRects().length);
if(!hit)return JSON.stringify({clicked:false});
for(const type of ['pointerover','pointerdown','mousedown','pointerup','mouseup','click']){
 hit.dispatchEvent(new MouseEvent(type,{bubbles:true,cancelable:true,composed:true,view:window}));}
return JSON.stringify({clicked:true,text:(hit.innerText||hit.value||'').trim().slice(0,40)});})()"""


async def _click_text(ctx, labels):
    expression = CLICK_TEXT_JS.replace("__LABELS__", json.dumps(labels, ensure_ascii=False))
    value = await ctx.tool("browser.evaluate", readonly=False, expression=expression)
    try:
        return json.loads(value) if isinstance(value, str) else {"clicked": False}
    except ValueError:
        return {"clicked": False}


async def wait_login(ctx, timeout):
    """等紫鸟自动登录；字段填好后才点提交，保存账号卡片可点时点它，先处理 cookie 弹窗与登录入口。"""
    deadline = asyncio.get_running_loop().time() + timeout
    state = await read(ctx)
    submits = 0
    device_clicks = 0
    entries = 0
    cookies = 0
    cards = 0
    rows_clicked = 0
    switches = 0
    while asyncio.get_running_loop().time() < deadline:
        gate = state.get("gate")
        if gate == "LOGGED_IN":
            return state
        # 亚马逊的“切换账户 / 选取账户”页：人工也是点一下账号卡片。
        # 先按元素点，再用坐标点一次（组件会吞掉部分脚本点击），都无效才交给上层。
        if state.get("switchAccount"):
            if switches >= 3:
                return state
            switches += 1
            selector = state.get("switchAccount")
            await ctx.tool("browser.real_click", readonly=False, selector=selector)
            await asyncio.sleep(2)
            state = await read(ctx)
            if state.get("gate") == "LOGGED_IN" or not state.get("switchAccount"):
                continue
            point = await ctx.tool("browser.evaluate", readonly=True, expression=(
                f"(()=>{{const e=document.querySelector({json.dumps(selector)});"
                "if(!e)return JSON.stringify({});const r=e.getBoundingClientRect();"
                "return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});})()"))
            try:
                center = json.loads(point) if isinstance(point, str) else {}
            except ValueError:
                center = {}
            if center.get("x"):
                await ctx.tool("browser.click_point", readonly=False,
                               x=center["x"], y=center["y"])
        if gate in {"BLOCKED", "CAPTCHA"}:
            return state
        if gate == "SIGNIN_REQUIRED" and state.get("emailFilled") and submits < 2:
            submits += 1
            await _click(ctx, state["nextButton"])
        elif gate == "PASSWORD_REQUIRED" and state.get("passwordFilled") and submits < 3:
            submits += 1
            await _click(ctx, state["nextButton"])
        elif gate == "MFA_REQUIRED" and state.get("otpFilled") and submits < 4:
            submits += 1
            await _click(ctx, state["nextButton"])
        elif gate == "MFA_DEVICE_REQUIRED" and device_clicks < 1:
            device_clicks += 1
            if state.get("deviceButton"):
                await _click(ctx, state["deviceButton"])
        elif gate in {"UNKNOWN", "LOGIN_URL_WITHOUT_FORM"}:
            if state.get("cookieText") and cookies < 1:
                cookies += 1
                await _click_text(ctx, [state["cookieText"]])
            elif state.get("savedAccount"):
                await _click(ctx, state["savedAccount"])
            elif state.get("signinUrl") and entries < 2:
                entries += 1
                await ctx.tool("browser.goto", readonly=False, url=state["signinUrl"])
            elif "/account-switcher" in str(state.get("loginHref") or ""):
                return state
        await asyncio.sleep(3)
        state = await read(ctx)
    return state


SWITCHER_PATH = "/account-switcher/default/merchantMarketplace?returnTo=%2Famazonsell%2Fbusiness"


ROW_RECT_JS = r"""(()=>{const code=__CODE__,labels=__LABELS__;const n=s=>(s||'').replace(/\s+/g,' ').trim().toLowerCase();
const names=new Set(labels.map(l=>l.toLowerCase()));
try{for(const loc of [document.documentElement.lang,...(navigator.languages||[]),'zh-CN','zh-TW','en','ja','de']){
 if(!loc)continue;const d=new Intl.DisplayNames([loc],{type:'region'});const v=d.of(code);if(v)names.add(v.trim().toLowerCase());}}catch(e){}
const rows=[...document.querySelectorAll('button.full-page-account-switcher-account-details')];
const hits=rows.filter(r=>{const t=n(r.innerText);
 return t&&[...names].some(x=>t===x||t.startsWith(x+' '));});
if(hits.length!==1)return JSON.stringify({found:false,hits:hits.length,
 rows:rows.slice(0,40).map(r=>n(r.innerText).slice(0,24))});
const b=hits[0];b.scrollIntoView({block:'center'});
const r=b.getBoundingClientRect();
const x=Math.round(r.x+r.width/2),y=Math.round(r.y+r.height/2);
const top=document.elementFromPoint(x,y);
return JSON.stringify({found:true,selected:/account-selected/.test(String(b.className)),
 x,y,inside:!!(top&&b.contains(top))});})()"""

# 确认控件是 kat-button，真正的按钮在它的 shadow root 里：JS 派发 click 不回走页面逻辑，
# 需要拿到按钮的真实坐标后用坐标点击。
CONFIRM_POINT_JS = r"""(()=>{const want=/^(选择账户|選取帳戶|select account)$/i;
const all=[...document.querySelectorAll('kat-button,kat-action-button')];
const host=all.find(e=>e.getAttribute('data-test')==='confirm-selection')||all.filter(e=>{
 const label=((e.getAttribute('label')||e.getAttribute('aria-label'))||'').trim();
 return want.test(label);}).pop();
if(!host)return JSON.stringify({found:false});
const inner=host.shadowRoot?host.shadowRoot.querySelector('button'):host;
const target=inner||host;
if(target.disabled||host.hasAttribute('disabled'))return JSON.stringify({found:false,reason:'DISABLED'});
host.scrollIntoView({block:'center'});
const r=target.getBoundingClientRect();
if(!r.width||!r.height)return JSON.stringify({found:false,reason:'NO_RECT'});
return JSON.stringify({found:true,x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2),
 label:(host.getAttribute('label')||'').trim()});})()"""


async def _wait_market_row(ctx, code, seconds):
    """等站点行渲染出来；列表没展开时点一次分组标题。"""
    deadline = asyncio.get_running_loop().time() + seconds
    expanded = False
    while asyncio.get_running_loop().time() < deadline:
        result = await ctx.tool("browser.evaluate", readonly=True,
                                expression=ROW_RECT_JS.replace("__CODE__", json.dumps(code))
                                .replace("__LABELS__", json.dumps(market_names(code),
                                                                  ensure_ascii=False)))
        point = json.loads(result) if isinstance(result, str) else {}
        if point.get("found"):
            return point
        if not expanded:
            expanded = True
            state = await read(ctx)
            if state.get("accountCard"):
                await ctx.tool("browser.real_click", readonly=False, selector=state["accountCard"])
                await asyncio.sleep(3)
                continue
        await asyncio.sleep(2)
    return None


async def _wait_row_state(ctx, code):
    """读一次目标站点行当前状态（是否已选中）。"""
    result = await ctx.tool("browser.evaluate", readonly=True,
                            expression=ROW_RECT_JS.replace("__CODE__", json.dumps(code))
                            .replace("__LABELS__", json.dumps(market_names(code), ensure_ascii=False)))
    return json.loads(result) if isinstance(result, str) else {}


async def switch_market(ctx, code, timeout, trace=None):
    """在店铺当前域名打开账号切换器，选中目标站点行，点底部确认，再回读落地站点。"""
    trace = trace if trace is not None else []
    label = CHINESE.get(code, code)
    state = await read(ctx)
    host = str(state.get("host") or "")
    trace.append({"step": "open", "url": str(state.get("loginHref"))[:80], "gate": state.get("gate"),
                  "name": state.get("countryText")})
    if not host.startswith("sellercentral."):
        raise RuntimeError(f"当前页面不是 Seller Central（{host or '未知域名'}），无法切换站点")
    # 页头的站点名会停留在上一次选择上，不能当作“已经切好”的依据；
    # 一律走一遍切换器，最终以调用方读到的 marketplaceId 为准。
    # 列表偶尔一直转圈不渲染：等一会儿，然后强制刷新，最多 3 次。
    url = f"https://{host}{SWITCHER_PATH}"
    row = None
    for attempt in range(1, 4):
        await ctx.tool("browser.goto", readonly=False, url=url)
        await asyncio.sleep(6)
        row = await _wait_market_row(ctx, code, min(12.0, timeout / 2))
        if row:
            break
        trace.append({"step": "row-wait", "attempt": attempt, "found": False})
        if attempt < 3:
            await asyncio.sleep(2)
    if not row:
        raise RuntimeError(f"站点列表刷新 3 次仍未加载出 {label} 的行（页面一直没渲染）")
    trace.append({"step": "row", "selected": bool(row.get("selected")), "inside": bool(row.get("inside")),
                  "x": row.get("x"), "y": row.get("y")})
    # 目标站点已经是当前站点时，再点一次行会取消选中，确认按钮就点不动了。
    if not row.get("selected"):
        if not row.get("inside"):
            raise RuntimeError(f"找到 {label} 的站点行，但点击位置被其它元素挡住")
        hit = await ctx.tool("browser.evaluate", readonly=True, expression=(
            f"(()=>{{const e=document.elementFromPoint({int(row['x'])},{int(row['y'])});"
            "return e?e.tagName+'.'+String(e.className).slice(0,40):'none'})()"))
        trace.append({"step": "row-hit", "element": str(hit)[:60]})
        await ctx.tool("browser.click_point", readonly=False, x=row["x"], y=row["y"])
        await asyncio.sleep(1)
        after = await _wait_row_state(ctx, code)
        trace.append({"step": "row-after", "selected": bool((after or {}).get("selected"))})
    confirm = None
    for _ in range(10):
        result = await ctx.tool("browser.evaluate", readonly=True, expression=CONFIRM_POINT_JS)
        point = json.loads(result) if isinstance(result, str) else {}
        if point.get("found"):
            await ctx.tool("browser.click_point", readonly=False, x=point["x"], y=point["y"])
            confirm = point
            break
        trace.append({"step": "confirm-wait", "reason": point.get("reason")})
        await asyncio.sleep(1)
    if not confirm:
        raise RuntimeError(f"选中了 {label}，但页面上没有可点的「选择账户」按钮")
    trace.append({"step": "confirm", "x": confirm.get("x"), "y": confirm.get("y")})
    # 点完确认先等页面离开选择器；切换是否真的生效由调用方用 marketplaceId 判定。
    deadline = asyncio.get_running_loop().time() + min(timeout, 20)
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(2)
        state = await read(ctx)
        href = str(state.get("loginHref") or "")
        if href and "/account-switcher" not in href:
            trace.append({"step": "landed", "url": href[:80]})
            return {"ok": True, "url": href}
    state = await read(ctx)
    trace.append({"step": "stuck", "url": str(state.get("loginHref"))[:80], "gate": state.get("gate")})
    raise RuntimeError(f"点了 {label} 的站点行和选择账户，页面仍停在站点选择器")


async def _home_url(ctx):
    """店铺窗口的启动页（紫鸟给店铺配置的首页）；连接方式不提供时返回 None。"""
    value = await ctx.tool("browser.home", readonly=True)
    return str(value) if value else None


async def prepare(ctx, marketplace_id, timeout, trace=None):
    """从店铺已登录的首页进入，需要时切到目标站点；返回 (页面状态, 站点代码)。"""
    code = MARKET_CODES.get(str(marketplace_id))
    host = CODE_HOSTS.get(code)
    if not code or not host:
        raise ValueError(f"站点 {marketplace_id} 没有对应的 Seller Central 地址")
    # 直接打开目标站点时，未登录的站点只会给一张营销页；先从店铺自己的首页进，
    # 那里才有可用的登录态和账号切换器。
    # 店铺窗口打开时就在它自己的首页上，先接住这个页面；只有不在 Seller Central 时
    # 才导航到店铺配置的首页。直接从目标站点域名起跳会触发亚马逊重新认证。
    state = await read(ctx)
    if not str(state.get("host") or "").startswith("sellercentral."):
        start = await _home_url(ctx) or f"https://{host}/"
        await ctx.tool("browser.goto", readonly=False, url=start)
    state = await wait_login(ctx, timeout)
    if state.get("gate") in {"BLOCKED", "CAPTCHA"}:
        return state, code
    if state.get("gate") == "LOGGED_IN" and name_matches(code, state.get("countryText")):
        return state, code
    # 已登录页面也会出现带邮箱的账号区，不能只凭 switchAccount 判定登录失效。
    if state.get("switchAccount") and state.get("gate") != "LOGGED_IN":
        # 卡片点了不跳转时，重新从店铺首页进入一次；人工遇到这种情况也是刷新再点。
        start = await _home_url(ctx) or f"https://{host}/"
        await ctx.tool("browser.goto", readonly=False, url=start)
        state = await wait_login(ctx, timeout)
        if state.get("switchAccount") and state.get("gate") != "LOGGED_IN":
            raise RuntimeError("登录态失效：停在亚马逊「切换账户」页，点账号卡片和刷新后仍不跳转")
    await switch_market(ctx, code, timeout, trace=trace)
    state = await wait_login(ctx, timeout)
    if state.get("switchAccount") and state.get("gate") != "LOGGED_IN":
        raise RuntimeError("登录态失效：切站点后停在亚马逊「切换账户」页，点账号卡片不跳转")
    return state, code
