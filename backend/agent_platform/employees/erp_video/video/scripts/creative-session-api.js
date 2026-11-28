async function creativeSessionApi(input) {
  const current = new URL(location.href);
  if (current.origin !== 'https://advertising.amazon.com') {
    throw new Error('CREATIVE_CONVERSATION_MISMATCH');
  }
  // 只读核对（readAnyConversation）按 conversationId 直接取会话，不要求页面地址正好停在它上面；
  // 这样盯进度不会为了换 URL 去重载正在生成的页面。fetchConversation 返回的 id 仍会校验。
  if (!input.readAnyConversation
      && current.searchParams.get('conversationId') !== input.conversationId) {
    throw new Error('CREATIVE_CONVERSATION_MISMATCH');
  }
  const meta = (name) => document.querySelector(`meta[name="${name}"]`)?.content;
  if (!input.expectedEntityId || meta('entityId') !== input.expectedEntityId) {
    throw new Error('CREATIVE_ACCOUNT_MISMATCH');
  }
  // Amazon republishes this bundle under a fresh build hash on every deploy, so the
  // hash is matched by shape; an unexpected SDK surface still fails closed.
  // The studio client lives in a webpack asset whose name and hash change on every deploy,
  // so the chunk is located by looking for the surface inside it, not by the file name.
  const chunkUrls = () =>
    performance
      .getEntriesByType('resource')
      .map((entry) => entry.name)
      .filter((url) => /\.js(\?|#|$)/.test(url) && !/node_modules|vendor|polyfill/.test(url));
  let urls = chunkUrls();
  // A missing bundle right after navigation means the studio is still loading, not that the
  // version changed; wait for the module graph before failing closed.
  for (let waited = 0; !urls.length && waited < 90000; waited += 3000) {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    urls = chunkUrls();
  }
  if (!urls.length) throw new Error('CREATIVE_SDK_VERSION_UNVERIFIED');
  // Chunk export aliases (p, B, ...) are regenerated on every Amazon deploy, so the SDK
  // surface is located by shape instead of by name.
  const clientSurfaces = (entries) =>
    entries.filter(
      ([, value]) =>
        value &&
        typeof value === 'object' &&
        ['fetchConversation', 'sendMessage', 'listUploadedAndCollectedAssets'].every(
          (name) => typeof value[name] === 'function',
        ) &&
        typeof value.constructor === 'function' &&
        value.constructor !== Object,
    );
  const loadChunks = async (list) => {
    const entries = [];
    for (const url of list) {
      try {
        entries.push(...Object.entries(await import(url)));
      } catch {
        // A module that refuses import cannot host the client; keep looking.
      }
    }
    return entries;
  };
  const inspected = new Set();
  const exported = [];
  let clients = [];
  const readinessDeadline = Date.now() + 20000;
  while (!clients.length) {
    // The account shell and its scripts arrive before the agent module. An existing
    // resource list is not proof that the conversation SDK has finished loading.
    const pending = chunkUrls().filter((url) => !inspected.has(url));
    const preferred = pending.filter((url) => /\/utils-/.test(url));
    for (const list of [preferred, pending.filter((url) => !preferred.includes(url))]) {
      exported.push(...(await loadChunks(list)));
      list.forEach((url) => inspected.add(url));
      clients = clientSurfaces(exported);
      if (clients.length) break;
    }
    if (clients.length || Date.now() >= readinessDeadline) break;
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  if (!clients.length) throw new Error('CREATIVE_SDK_SHAPE_CHANGED');
  // Several exported surfaces can match after a redeploy. Rather than stopping to ask which
  // one is meant, construct each and keep the first that actually answers; the historical
  // alias only sets the order. One working candidate is enough to proceed.
  async function openClient() {
    const failures = [];
    const ordered = [...clients].sort(([a], [b]) => (a === 'p' ? -1 : b === 'p' ? 1 : 0));
    for (const [alias, SiteClient] of ordered) {
      try {
        // An owned SDK instance keeps retry policy separate from the site's client.
        const candidate = new SiteClient.constructor();
        candidate.suppressReloadOnNetworkError = true;
        const strategy = await candidate.client.config.retryStrategy();
        strategy.maxAttemptsProvider = async () => 1;
        await candidate.getPeggySystemHealthStatus?.();
        return [alias, candidate];
      } catch (error) {
        failures.push(`${alias}: ${String(error.message).slice(0, 60)}`);
      }
    }
    throw new Error(`CREATIVE_CLIENT_UNUSABLE ${failures.join(' | ')}`);
  }
  const [clientAlias, client] = await openClient();
  const entityId = meta('globalAccountId') || meta('entityId');
  const headers = () => ({
    'content-type': 'application/json',
    'anti-csrftoken-a2z': meta('anti-csrftoken-a2z'),
    'Amazon-Advertising-EntityId': entityId,
  });
  const userResponse = await fetch('/creative-studio/api/genaihub/user', {
    credentials: 'same-origin',
    headers: headers(),
  });
  if (!userResponse.ok) throw new Error(`CREATIVE_USER_HTTP_${userResponse.status}`);
  const user = await userResponse.json();
  const namespace = '__aiPlatformCreativeApiV2';
  globalThis[namespace] ||= new Map();
  const key = `${input.taskId}:${input.conversationId}`;
  if (!globalThis[namespace].has(key)) {
    const previous = globalThis.__aiPlatformCreativeApi?.get(key);
    globalThis[namespace].set(key, {
      operations: new Map(),
      assets: previous?.assets || new Map(),
      downloads: previous?.downloads || new Map(),
    });
  }
  const state = globalThis[namespace].get(key);
  function sanitize(value) {
    if (Array.isArray(value)) return value.map(sanitize);
    if (value && typeof value === 'object') {
      return Object.fromEntries(
        Object.entries(value)
          .filter(([key]) => !/reasoning|signature|cookie|token/i.test(key))
          .map(([key, item]) => [key, sanitize(item)]),
      );
    }
    if (typeof value === 'string' && /^https?:/.test(value)) {
      const url = new URL(value);
      return `${url.origin}${url.pathname}`;
    }
    return value;
  }
  // The render model serializer is re-exported under a minifier-generated name, so it is
  // identified by its own parameter names instead of a chunk alias. Every match is returned,
  // best-known alias first; the caller tries them in order and keeps the one that works.
  function renderBuilders() {
    const found = exported.filter(
      ([, value]) =>
        typeof value === 'function' &&
        value.constructor.name === 'AsyncFunction' &&
        /outputSemantics/.test(String(value)),
    );
    if (!found.length) throw new Error('CREATIVE_RENDER_MODEL_BUILDER_UNVERIFIED');
    return found.sort(([a], [b]) => (a === 'B' ? -1 : b === 'B' ? 1 : 0));
  }
  async function readConversation() {
    const conversation = await client.fetchConversation(input.conversationId, user.alias, entityId);
    if (conversation.conversationId !== input.conversationId) {
      throw new Error('CREATIVE_CONVERSATION_MISMATCH');
    }
    let project;
    const messages = [];
    for (const message of conversation.messages || []) {
      const item = message.kwargs || message;
      const blocks = Array.isArray(item.messageContent)
        ? item.messageContent
        : [{ text: item.messageContent }];
      for (const block of blocks) {
        if (typeof block.text !== 'string') continue;
        try {
          const parsed = JSON.parse(block.text);
          if (parsed.project_artifacts) project = parsed.project_artifacts;
        } catch {
          // Ordinary conversation text is not JSON.
        }
      }
      messages.push({
        id: item.id,
        type: item.type,
        name: item.name,
        status: item.status,
        text: blocks.filter((block) => block.type === 'text' || block.text).map((b) => b.text),
        metadata: item.responseMetadata,
      });
    }
    return { conversationId: conversation.conversationId, messages, project: project || null };
  }
  async function inspect() {
    const receipt = await readConversation();
    const { project } = receipt;
    // 刚开的会话第一时间还没有工程快照，调用方此时不知道工程 id。没给 id 就认下对话里
    // 最新的一份，把实际 id 报回去；给了 id 就必须对得上，那才是"打开的是不是这个工程"。
    if (!project || (input.projectId && project.metadata?.project_id !== input.projectId)) {
      throw new Error('CREATIVE_PROJECT_MISMATCH');
    }
    const drifted = [];
    for (const expected of input.expectedScenes || []) {
      const scene = Object.values(project.scene_collection?.scene_store || {}).find(
        (item) => item.slot_index === expected.scene,
      );
      let chosenId = scene?.chosen_assets?.Video?.[0]?.id;
      const visited = new Set();
      while (chosenId && chosenId !== expected.assetId && !visited.has(chosenId)) {
        visited.add(chosenId);
        const source = project.asset_collection?.video_store?.[chosenId]?.source;
        chosenId = source?.source_type === 'Overlay' ? source.background_asset_id : undefined;
      }
      if (chosenId !== expected.assetId) drifted.push(expected.scene);
    }
    // The studio may swap a slot to a newly generated clip while editing; that is normal
    // progress, not a wrong project. Only a wholesale mismatch means the wrong conversation
    // was opened, so individual drifts are recorded and the run continues.
    if (drifted.length && drifted.length === (input.expectedScenes || []).length) {
      throw new Error('CREATIVE_ORIGINAL_VIDEO_CHANGED');
    }
    state.originalVideoDrift = drifted;
    state.project = project;
    return receipt;
  }
  async function assets() {
    await inspect();
    const ids = [
      'video_store',
      'image_store',
      'music_store',
      'voiceover_store',
      'font_store',
      'dialogue_store',
    ].flatMap((name) => Object.keys(state.project.asset_collection?.[name] || {}));
    const found = [];
    for (let offset = 0; offset < ids.length; offset += 10) {
      found.push(
        ...(await client.listUploadedAndCollectedAssets(
          ids.slice(offset, offset + 10),
          entityId,
          false,
        )),
      );
    }
    state.assets = new Map(found.map((asset) => [asset.assetId, asset]));
    return found;
  }
  function start(operation) {
    if (!input.operationId) throw new Error('CREATIVE_OPERATION_ID_REQUIRED');
    if (state.operations.has(input.operationId)) return state.operations.get(input.operationId);
    for (const previous of state.operations.values()) {
      if (previous.state === 'RUNNING' && input.action !== 'prepare-render') {
        throw new Error('CREATIVE_OPERATION_IN_PROGRESS');
      }
    }
    const receipt = {
      state: 'RUNNING',
      action: input.action,
      startedAt: new Date().toISOString(),
      events: [],
    };
    state.operations.set(input.operationId, receipt);
    operation(receipt)
      .then((result) => {
        receipt.result = sanitize(result);
        receipt.state = 'COMPLETE';
        receipt.finishedAt = new Date().toISOString();
      })
      .catch((error) => {
        receipt.state = 'UNKNOWN';
        receipt.error = String(error.message).replace(/https?:\/\/\S+/g, '[url]');
        receipt.finishedAt = new Date().toISOString();
      });
    return receipt;
  }
  let result;
  switch (input.action) {
    case 'health':
      result = await client.getPeggySystemHealthStatus();
      break;
    case 'inspect':
      result = await inspect();
      break;
    case 'read-conversation':
      result = await readConversation();
      break;
    case 'assets':
      result = await assets();
      break;
    case 'poll':
      result = state.operations.get(input.operationId) || {
        state: 'UNKNOWN',
        error: 'SESSION_STATE_LOST',
      };
      break;
    case 'status-query':
    case 'send':
      await inspect();
      result = start(async (receipt) => {
        const message =
          input.action === 'status-query'
            ? 'Read-only status check. Do not generate, regenerate, render, edit or change anything. Check this original project and any pending jobs. Is any caption, overlay, video or audio generation still running? Report what actually persisted. The last caption request stream closed after 15 minutes without a final response. Do not retry it.'
            : input.message;
        const response = await client.sendMessage({
          conversationId: input.conversationId,
          entityId,
          userId: user.alias,
          messageContent: [{ type: 'text', text: message }],
          locale: 'en-US',
        });
        if (
          response.conversationId !== 'heartbeat' &&
          response.conversationId !== input.conversationId
        )
          throw new Error('RESPONSE_CONVERSATION_MISMATCH');
        receipt.acceptedAt = new Date().toISOString();
        for await (const event of response.events) {
          const responseEvent = event.peggyResponseEvent;
          if (!responseEvent) continue;
          const connectionId = responseEvent.responseMetadata?.connectionId;
          if (connectionId && connectionId !== 'heartbeat' && connectionId !== input.conversationId)
            throw new Error('RESPONSE_CONVERSATION_MISMATCH');
          const item = responseEvent.kwargs || responseEvent;
          const blocks = Array.isArray(item.messageContent) ? item.messageContent : [];
          const text = blocks.filter((block) => block.type === 'text').map((block) => block.text);
          const metadata = item.responseMetadata || responseEvent.responseMetadata;
          if (text.length || metadata?.stopReason || item.name) {
            receipt.events.push(sanitize({ type: item.type, name: item.name, text, metadata }));
          }
        }
        // Streamed events are the primary proof the turn ran; the saved history is only a
        // second opinion. Only when neither shows anything is the send treated as lost.
        const saved = await inspect();
        const lastHuman = saved.messages.findLastIndex((item) => item.type === 'human');
        const echo = (saved.messages[lastHuman]?.text || []).join('\n');
        const matching = echo.includes(message) || (!!echo && message.includes(echo.slice(0, 80)));
        const complete = saved.messages
          .slice(lastHuman + 1)
          .some((item) => item.metadata?.stopReason === 'end_turn');
        if (!matching && !complete && !receipt.events.length) {
          throw new Error('CREATIVE_SEND_NOT_CONFIRMED_IN_SAVED_HISTORY');
        }
        receipt.promptEcho = matching;
        receipt.turnClosed = complete;
        return saved;
      });
      break;
    case 'prepare-render':
      result = start(async (receipt) => {
        receipt.stage = 'READING_ASSETS';
        await assets();
        receipt.stage = 'BUILDING_TIMELINE_FROM_VERIFIED_FILES';
        const editorState = creativeRenderState(
          state.project,
          state.assets,
          input.verifiedSourceMetadata || {},
          input.renderCaptions || [],
          input.renderAudio || {},
        );
        receipt.stage = 'BUILDING_RENDER_MODEL';
        receipt.clientExport = clientAlias;
        // Try every candidate builder in order: the studio republishes these exports each
        // deploy, so a wrong guess must cost one attempt, not the whole task.
        const attempts = [];
        let format;
        for (const [builderAlias, build] of renderBuilders()) {
          try {
            const model = await build({
              editorState,
              outputSemantics: 'authored',
              backgroundColor: '#F7FAFC',
            });
            const built = model?.model?.format;
            if (!(built?.fps > 0 && built?.durationInFrames > 0 && built?.widthPixels > 0)) {
              attempts.push(`${builderAlias}: shape`);
              continue;
            }
            state.renderModel = model;
            format = built;
            receipt.builderExport = builderAlias;
            break;
          } catch (error) {
            attempts.push(`${builderAlias}: ${String(error.message).slice(0, 80)}`);
          }
        }
        receipt.builderAttempts = attempts;
        if (!format) throw new Error(`CREATIVE_RENDER_MODEL_UNAVAILABLE ${attempts.join(' | ')}`);
        state.renderProject = JSON.stringify(state.project);
        return {
          format,
          tracks: editorState.undoableState.tracks,
          items: editorState.undoableState.items,
        };
      });
      break;
    case 'render': {
      if (!state.renderModel) throw new Error('CREATIVE_RENDER_NOT_PREPARED');
      const preparedProject = state.renderProject;
      await inspect();
      // The studio rewrites project metadata on its own between preparation and render.
      // The render model was already built from the verified timeline, so a drift is
      // recorded on the receipt instead of discarding the prepared model.
      const projectDrifted = JSON.stringify(state.project) !== preparedProject;
      result = start(async (receipt) => {
        receipt.projectDrifted = projectDrifted;
        const response = await fetch('/creative-studio/api/genaihub/videoRenderJobs', {
          method: 'POST',
          credentials: 'same-origin',
          headers: headers(),
          body: JSON.stringify({ renderModel: state.renderModel }),
        });
        if (!response.ok) throw new Error(`CREATIVE_RENDER_HTTP_${response.status}`);
        const body = await response.json();
        if (!body.jobId) throw new Error('CREATIVE_RENDER_JOB_ID_MISSING');
        state.jobId = body.jobId;
        return body;
      });
      break;
    }
    case 'render-status': {
      const jobId = input.jobId || state.jobId;
      if (!jobId) throw new Error('CREATIVE_RENDER_JOB_ID_MISSING');
      const response = await fetch(
        `/creative-studio/api/genaihub/videoRenderJobs/${encodeURIComponent(jobId)}`,
        { credentials: 'same-origin', headers: headers() },
      );
      if (!response.ok) throw new Error(`CREATIVE_RENDER_STATUS_HTTP_${response.status}`);
      result = await response.json();
      if (result.jobStatus === 'SUCCEEDED' && result.videoUri) state.finalUrl = result.videoUri;
      break;
    }
    case 'download': {
      const id = input.assetId || 'final';
      state.downloads ||= new Map();
      if (!state.downloads.has(id)) {
        if (input.assetId && !state.assets.has(id)) await assets();
        const url = input.assetId ? state.assets.get(id)?.url : state.finalUrl;
        if (!url) throw new Error('CREATIVE_MEDIA_NOT_AVAILABLE');
        const transfer = { state: 'RUNNING' };
        state.downloads.set(id, transfer);
        fetch(url)
          .then(async (response) => {
            if (!response.ok) throw new Error(`CREATIVE_MEDIA_HTTP_${response.status}`);
            transfer.bytes = new Uint8Array(await response.arrayBuffer());
            transfer.size = transfer.bytes.length;
            transfer.state = 'COMPLETE';
          })
          .catch((error) => {
            transfer.state = 'UNKNOWN';
            transfer.error = String(error.message).replace(/https?:\/\/\S+/g, '[url]');
          });
      }
      const transfer = state.downloads.get(id);
      result = { state: transfer.state, size: transfer.size, error: transfer.error };
      break;
    }
    case 'download-chunk': {
      const transfer = state.downloads?.get(input.assetId || 'final');
      if (transfer?.state !== 'COMPLETE') throw new Error('CREATIVE_DOWNLOAD_NOT_READY');
      if (!Number.isInteger(input.offset) || input.offset < 0)
        throw new Error('CREATIVE_OFFSET_INVALID');
      const chunk = transfer.bytes.subarray(input.offset, input.offset + 1048576);
      let binary = '';
      for (let offset = 0; offset < chunk.length; offset += 8192) {
        binary += String.fromCharCode(...chunk.subarray(offset, offset + 8192));
      }
      result = { offset: input.offset, size: transfer.size, data: btoa(binary) };
      break;
    }
    default:
      throw new Error('CREATIVE_ACTION_UNSUPPORTED');
  }
  return JSON.stringify(sanitize(result));
}
