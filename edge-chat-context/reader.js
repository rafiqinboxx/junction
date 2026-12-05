/* Read rendered page content only. Never submit a prompt or retrieve session tokens. */
(() => {
  if (!globalThis.JarvisReaderTracking) {
    globalThis.JarvisReaderTracking = true;
    for (const event of ['pointerdown','keydown']) addEventListener(event, value => {
      if (value.isTrusted) globalThis.JarvisReaderUserInput = true;
    }, true);
  }
  const idPattern = '[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}';
  const personal = new RegExp(`^(?:/g/[\\w-]+)?/c/(${idPattern})/?$`, 'i');
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const shown = element => element.getClientRects().length > 0;
  function shadowOf(element) {
    try { return element.shadowRoot || globalThis.chrome?.dom?.openOrClosedShadowRoot(element); }
    catch (_) { return null; }
  }
  function queryAll(selector, root = document) {
    const found = [...root.querySelectorAll(selector)];
    for (const element of root.querySelectorAll('*')) {
      const shadow = shadowOf(element);
      if (shadow) found.push(...queryAll(selector, shadow));
      if (element.tagName === 'IFRAME') {
        try {
          if (element.contentDocument?.location.origin === location.origin) found.push(...queryAll(selector, element.contentDocument));
        } catch (_) { /* No access to cross-origin frames. */ }
      }
    }
    return found;
  }
  const queryOne = (selector, root = document) => queryAll(selector, root)[0] || null;
  function turnLabel(element) {
    const text = (element.textContent || '').trim().replace(/\s+/g, ' ');
    if (/^you said:\s*(?:you)?$/i.test(text)) return 'you said:';
    if (/^chatgpt said:\s*(?:chatgpt)?$/i.test(text)) return 'chatgpt said:';
    return /^latest response$/i.test(text) ? 'latest response' : '';
  }
  function discoveryWake(ms) {
    // React may hydrate after tab.status is complete. Observe rendered changes
    // instead of relying only on timers in an inactive/throttled tab.
    if (!globalThis.MutationObserver) return pause(ms);
    return new Promise(resolve => {
      let timer;
      const observer = new MutationObserver(() => { observer.disconnect(); clearTimeout(timer); resolve(); });
      observer.observe(document, {childList:true, subtree:true});
      for (const element of queryAll('*')) {
        const root=shadowOf(element);
        if (root) observer.observe(root, {childList:true, subtree:true});
      }
      timer=setTimeout(() => { observer.disconnect(); resolve(); }, ms);
    });
  }
  function linkRow(anchor) {
    const url = new URL(anchor.href, location.origin);
    const match = url.origin === 'https://chatgpt.com' && personal.exec(url.pathname);
    if (!match || anchor.closest('[data-pinned="true"], [data-testid*="pinned"]')) return null;
    return {id:match[1].toLowerCase(), url:url.origin + url.pathname.replace(/\/$/, ''),
      project_name:(anchor.closest('[aria-label^="Chats in "]')?.getAttribute('aria-label') || '').replace(/^Chats in /, ''),
      title:(anchor.querySelector('[data-testid="history-item-title"]')?.textContent || anchor.textContent).trim().slice(0, 200)};
  }
  function recentRows() {
    // A named history section avoids mistaking arbitrary chat links
    // in an assistant reply for recent account history. Unknown structures fail closed.
    const heading = queryAll('h1,h2,h3,[role="heading"],[aria-label],[aria-roledescription],span,div')
      .find(node => shown(node) && !node.closest('[data-message-author-role]') &&
        /^(your chats|recent chats|recents|chat history)$/i.test((node.getAttribute('aria-label') || node.textContent).trim()));
    let section = heading?.parentElement;
    while (section && section !== document.body) {
      const links = queryAll('a[href]', section).filter(shown)
        .filter(anchor => !heading.compareDocumentPosition || (heading.compareDocumentPosition(anchor) & 4))
        .map(linkRow).filter(Boolean);
      if (links.length) {
        const unique = [...new Map(links.map(row => [row.id, row])).values()];
        return unique.slice(0, 24);
      }
      section = section.parentElement || section.getRootNode?.().host;
    }
    return [];
  }
  async function discover() {
    const began = Date.now();
    let opened = false;
    while (Date.now() - began < 35000) {
      if (globalThis.JarvisReaderUserInput) throw new Error('Reader paused because you interacted with its window.');
      const rows = recentRows();
      if (rows.length) return rows;
      // Hydration may briefly expose the toggle before the list. Do not collapse
      // an already-open sidebar just because its conversations are still loading.
      if (!opened) {
        const buttons = queryAll('button,[role="button"],[aria-label="Home"],[title="Home"]').filter(shown);
        const label = node => node.getAttribute('aria-label') || node.getAttribute('title') || node.textContent.trim();
        const button = buttons.find(node => /^(open sidebar|expand sidebar)$/i.test(label(node)))
          || buttons.find(node => /^home$/i.test(label(node)))
          || buttons.find(node => /^toggle sidebar$/i.test(label(node)));
        if (button) {
          button.focus?.();
          const options = {bubbles:true, composed:true, cancelable:true, button:0, detail:1};
          if (globalThis.PointerEvent && button.dispatchEvent) {
            button.dispatchEvent(new PointerEvent('pointerover', {...options, pointerType:'mouse', pointerId:1, isPrimary:true}));
            button.dispatchEvent(new MouseEvent('mouseover', options));
            button.dispatchEvent(new MouseEvent('mouseenter', {...options, bubbles:false}));
            await pause(500);
            const hovered = recentRows();
            if (hovered.length) return hovered;
            button.dispatchEvent(new PointerEvent('pointerdown', {...options, pointerType:'mouse', pointerId:1, isPrimary:true, buttons:1}));
            button.dispatchEvent(new PointerEvent('pointerup', {...options, pointerType:'mouse', pointerId:1, isPrimary:true, buttons:0}));
            button.dispatchEvent(new MouseEvent('click', options));
          } else button.click();
          opened = true;
        }
      }
      if (queryOne('a[href*="/auth/login"],button[data-testid="login-button"]')) {
        throw new Error('ChatGPT is signed out in this Edge profile. Sign in to chatgpt.com, then retry.');
      }
      await discoveryWake(500);
    }
    const labels = queryAll('[aria-label],h1,h2,h3,span,div')
      .map(node => (node.getAttribute('aria-label') || node.textContent || '').trim())
      .filter(label => label.length < 60 && /recent|your chats|chat history|sidebar/i.test(label));
    const links = queryAll('a[href]').filter(shown).map(linkRow).filter(Boolean).length;
    const roots = [...document.querySelectorAll('*')].filter(node => shadowOf(node)).length;
    const frames = [...document.querySelectorAll('iframe')].map(node => { try { return new URL(node.src).hostname; } catch (_) { return 'inline'; }});
    const controls = queryAll('button,[role="button"]').filter(shown).map(node => node.getAttribute('aria-label') || node.getAttribute('title') || node.textContent.trim()).filter(label => label.length < 45).slice(0,12);
    throw new Error(`Recent-chat read failed. Page ${location.pathname}, ${document.visibilityState}. Elements ${queryAll('*').length}, roots ${roots}, frames ${frames.join(',') || 'none'}, links ${links}. Labels ${[...new Set(labels)].slice(0,4).join(', ') || 'none'}. Controls ${controls.join('|') || 'none'}. Opened ${opened}.`);
  }
  async function projectLinks() {
    return [...new Map(queryAll('a[href]').filter(shown).flatMap(node=>{
      const url=new URL(node.href,location.origin);
      if (url.origin!==location.origin || !/^\/g\/g-p-[a-f0-9]{32}(?:-[^/]+)?\/project$/i.test(url.pathname)) return [];
      return [[url.pathname,{url:url.origin+url.pathname,title:(node.innerText||node.textContent||'Project').trim().slice(0,90)}]];
    })).values()].slice(0,4);
  }
  async function projectChats() {
    const began=Date.now();
    while(Date.now()-began<12000) {
      if(globalThis.JarvisReaderUserInput)throw new Error('Reader paused because you interacted with its window.');
      const rows=queryAll('a[href]').filter(shown).map(linkRow).filter(Boolean);
      if(rows.length)return [...new Map(rows.map(r=>[r.id,{...r,discovery_origin:'project_listing'}])).values()].slice(0,12);
      await discoveryWake(500);
    }
    return [];
  }
  function messages() {
    const annotated = queryAll('[data-message-author-role]').map((element, index) => {
      const role = element.getAttribute('data-message-author-role');
      if (!['user', 'assistant'].includes(role)) return null;
      const content = queryOne('.markdown, .whitespace-pre-wrap', element) || element;
      const text = content.innerText.trim();
      if (!text) return null;
      const time = element.getAttribute('data-message-updated-at');
      return {id:element.getAttribute('data-message-id') || element.closest('[data-message-id]')?.getAttribute('data-message-id') || `position-${index}`,
        role, text, source_updated_at:time && /(?:Z|[+-]\d{2}:\d{2})$/i.test(time) && Number.isFinite(Date.parse(time)) ? new Date(time).toISOString() : null};
    }).filter(Boolean);
    if (annotated.length) return annotated;
    // The newer ChatGPT Work layout labels turns with accessible headings instead
    // of data-message-author-role. Read between those source-authored boundaries.
    const root = queryOne('[aria-label="Conversation"]') || document;
    const headings = queryAll('h4,[role="heading"]', root)
      .filter(element => turnLabel(element));
    function plain(node) {
      if (node.nodeType === 3) return node.textContent;
      if (node.nodeType === 1 && (['BUTTON','SVG','TEXTAREA','INPUT','SELECT'].includes(node.tagName)
          || node.getAttribute('role') === 'button' || node.getAttribute('aria-hidden') === 'true')) return '';
      if (node.nodeType === 1 && turnLabel(node)
          && (node.tagName === 'H4' || node.getAttribute('role') === 'heading')) return '';
      const text = [...(shadowOf(node)?.childNodes || node.childNodes)].map(plain).join('');
      if (node.tagName === 'PRE') return '\n```\n' + text + '\n```\n';
      return ['DIV','P','LI','SECTION','ARTICLE','BR'].includes(node.tagName) ? text + '\n' : text;
    }
    return headings.flatMap((heading, index) => {
      const label = turnLabel(heading);
      // Without the next boundary there is no safe end before the composer.
      if (label === 'latest response' || !headings[index + 1]) return [];
      let text;
      if (!heading.getRootNode || heading.getRootNode() === headings[index + 1].getRootNode()) {
        const range = document.createRange();
        range.setStartAfter(heading);
        range.setEndBefore(headings[index + 1]);
        text = plain(range.cloneContents()).trim();
      } else {
        // Separate turn components may each have their own shadow root.
        const scope = heading.getRootNode();
        const roles = queryAll('h4,[role="heading"]', scope).filter(node => ['you said:', 'chatgpt said:'].includes(turnLabel(node)));
        if (roles.length !== 1) return [];
        text = plain(scope).trim();
      }
      if (!text) return [];
      return [{id:heading.closest('[data-message-id]')?.getAttribute('data-message-id') || `rendered-turn-${index}`,
        role:label === 'you said:' ? 'user' : 'assistant', text, source_updated_at:null}];
    });
  }
  async function conversation(expectedId, options = {}) {
    const began = Date.now();
    let prior = '', stable = 0;
    function latestBoundary() {
      return queryAll('h4,[role="heading"]',queryOne('[aria-label="Conversation"]') || document).find(node=>turnLabel(node)==='latest response');
    }
    function projectBreadcrumb() {
      const project=location.pathname.match(/^\/g\/(g-p-[a-f0-9]{32})/i)?.[1];
      if (!project) return null;
      function label(node) {
        if (node.nodeType===3) return node.textContent || '';
        const children=shadowOf(node)?.childNodes || node.childNodes || [];
        return [...children].map(label).join('');
      }
      for (const node of queryAll('a[href],[role="link"]')) {
        const href=node.href || node.getAttribute?.('href');
        if (!href || !shown(node)) continue;
        let path;try {path=new URL(href,location.origin).pathname;} catch {continue;}
        if (!path.toLowerCase().startsWith('/g/'+project.toLowerCase()) || !path.endsWith('/project')) continue;
        const name=(node.innerText || label(node) || node.getAttribute?.('aria-label') || '').trim();
        if (name) return {id:project,url:href,label:name.slice(0,90)};
      }
      return null;
    }
    function renderedIdentity() {
      const pattern=/\/c\/([a-f0-9-]{36})(?:[/?#]|$)/i;
      const skip=queryAll('a[href]').find(node=>/^skip to content$/i.test((node.textContent||'').trim()));
      const skipId=skip?.href?.match(pattern)?.[1]?.toLowerCase();
      if (skipId) return skipId;
      const attribute=queryOne('[data-conversation-id]')?.getAttribute('data-conversation-id');
      if (attribute) return attribute.toLowerCase();
      // A full document navigation can bind a standard-layout page without a
      // conversation-specific Skip link. SPA URL changes alone cannot.
      return globalThis.performance?.getEntriesByType?.('navigation')?.[0]?.name?.match(pattern)?.[1]?.toLowerCase() || null;
    }
    function reachLatest() {
      if (options.observeOnly) return;
      const bottom=queryAll('button').find(node=>/^(scroll to bottom|jump to latest)$/i.test(node.getAttribute('aria-label')||''));
      if (bottom) bottom.click();
      const boundary=latestBoundary();
      if (boundary) boundary.scrollIntoView?.({block:'end',behavior:'instant'});
      const root=queryOne('[aria-label="Conversation"]');
      for (let node=root;node && node!==document.body;node=node.parentElement || node.getRootNode?.().host) {
        if (node.scrollHeight>node.clientHeight+10) node.scrollTop=node.scrollHeight;
      }
    }
    while (Date.now() - began < 45000) {
      if (!options.observeOnly && globalThis.JarvisReaderUserInput) throw new Error('Reader paused because you interacted with its window.');
      reachLatest();
      const match = personal.exec(location.pathname);
      const identity=renderedIdentity();
      const rows = match && match[1].toLowerCase() === expectedId && identity === expectedId ? messages() : [];
      if (!rows.length) {
        const error=queryAll('[role="alert"],[data-testid="conversation-error"],h1').filter(shown).find(node=>/unable to load conversation|conversation not found|conversation unavailable|you do not have access|conversation (?:has been |was )?deleted/i.test(node.textContent));
        if (error) {
          const evidence=error.textContent.trim().slice(0,1000);
          return {unavailable:{status:/^(?:This )?conversation (?:has been |was )?deleted[.!]?$/i.test(evidence)?'confirmed_deleted':'explicitly_unavailable',evidence}};
        }
      }
      const fingerprint = JSON.stringify(rows);
      stable = rows.length && fingerprint === prior ? stable + 1 : 0;
      prior = fingerprint;
      const streaming = queryOne('[data-testid="stop-button"],button[aria-label="Stop generating"]');
      const boundary=latestBoundary();
      const standardTurns=queryAll('[data-message-author-role]');
      const latestVerified=!!boundary || !!(standardTurns.length && !queryAll('button').some(node=>/^(scroll to bottom|jump to latest)$/i.test(node.getAttribute('aria-label')||'')));
      if (rows.length && stable >= 3 && !streaming && latestVerified) {
        if (rows.some(row => row.text.length > 50000)) throw new Error('A rendered message exceeds the safe read limit. Saved data was kept.');
        const updated = queryOne('[data-conversation-updated-at]')?.getAttribute('data-conversation-updated-at');
        return {messages:rows.slice(-200), project_name:projectBreadcrumb()?.label || '', content_limited:true, capture_audit:{project_breadcrumb:projectBreadcrumb(),rendered_conversation_id:identity,rendered_identity_verified:identity===expectedId,latest_window_verified:latestVerified,read_basis:options.observeOnly?'existing_open_tab_read_only':'owned_tab_latest_boundary',ending_boundary:boundary?'Latest response':'latest standard message',latest_message_id:rows.at(-1)?.id,rendered_messages:rows.length,captured_messages:Math.min(rows.length,200),latest_role:rows.at(-1)?.role,latest_assistant_present:rows.at(-1)?.role==='assistant',older_messages_loading:queryAll('[role="status"]').some(node=>/loading older/i.test(node.textContent)),basis:'Rendered message boundaries; stable after hydration; bounded latest window; attachments not read'},
          source_updated_at:updated && /(?:Z|[+-]\d{2}:\d{2})$/i.test(updated) && Number.isFinite(Date.parse(updated)) ? new Date(updated).toISOString() : null};
      }
      await pause(600);
    }
    const roles = queryAll('[data-message-author-role]').length;
    const headings = queryAll('h1,h2,h3,h4,h5,h6,[role="heading"]')
      .map(node => node.textContent.trim()).filter(text => /^(you said|chatgpt said|latest response)/i.test(text)).slice(0,8);
    throw new Error(`Message read failed. Page ${location.pathname}, ${document.visibilityState}. Role-marked messages ${roles}. Turn headings ${headings.join('|') || 'none'}. Saved data retained.`);
  }
  globalThis.JarvisChatReader = {discover, conversation, projectLinks, projectChats};
})();
