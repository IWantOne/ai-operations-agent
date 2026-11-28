async function creativeStartApi(input) {
  if (location.origin !== 'https://advertising.amazon.com')
    throw new Error('CREATIVE_ORIGIN_MISMATCH');
  // The studio landing page never fetches the chat bundle, so a shell that never became ready
  // is recovered by entering the observed agent route. That decision needs no page metadata,
  // because a failed landing page is exactly the case where the metadata is missing.
  if (input.action === 'navigate') {
    const target = new URL(input.url);
    if (target.origin !== location.origin || target.pathname !== '/creative-studio/creative-agent')
      throw new Error('CREATIVE_NAVIGATION_REFUSED');
    if (input.reload) location.reload();
    else location.assign(target.href);
    return JSON.stringify({
      state: input.reload ? 'RELOADING' : 'NAVIGATING',
      url: target.href,
    });
  }
  const meta = (name) => document.querySelector(`meta[name="${name}"]`)?.content;
  if (!input.expectedEntityId || meta('entityId') !== input.expectedEntityId)
    throw new Error('CREATIVE_ACCOUNT_MISMATCH');
  const existing = Boolean(input.conversationId || input.projectId);
  const uploadActions = [
    'await-ready',
    'frame-status',
    'stage-frame',
    'adopt-frames',
    'upload-frame',
    'start-poll',
  ];
  if (
    !input.taskId ||
    (existing &&
      (!input.conversationId ||
        !input.projectId ||
        !/^[a-f0-9]{64}$/.test(input.uploadRevisionSha || '') ||
        !uploadActions.includes(input.action)))
  )
    throw new Error('CREATIVE_NEW_TASK_BINDING_REQUIRED');
  if (
    existing &&
    new URL(location.href).searchParams.get('conversationId') !== input.conversationId
  )
    throw new Error('CREATIVE_CONVERSATION_MISMATCH');
  const namespace = '__aiPlatformCreativeStartV1';
  globalThis[namespace] ||= new Map();
  const stateKey = existing
    ? `${input.taskId}:${input.conversationId}:${input.uploadRevisionSha}`
    : input.taskId;
  if (!globalThis[namespace].has(stateKey))
    globalThis[namespace].set(stateKey, { frames: new Map(), operations: new Map() });
  const state = globalThis[namespace].get(stateKey);
  if (input.action === 'frame-status') {
    const frame = state.frames.get(input.scene);
    return JSON.stringify({
      size: frame?.size || 0,
      sha256: frame?.sha256,
      assetId: frame?.assetId,
    });
  }
  const hash = async (bytes) =>
    Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)))
      .map((byte) => byte.toString(16).padStart(2, '0'))
      .join('');
  if (input.action === 'stage-frame') {
    if (!/^scene0[1-9]$/.test(input.scene) || !/^[a-f0-9]{64}$/.test(input.sha256))
      throw new Error('CREATIVE_FRAME_IDENTITY_INVALID');
    let frame = state.frames.get(input.scene);
    if (!frame) {
      frame = { sha256: input.sha256, chunks: [], size: 0 };
      state.frames.set(input.scene, frame);
    }
    if (frame.sha256 !== input.sha256 || frame.assetId || frame.size !== input.offset)
      throw new Error('CREATIVE_FRAME_STAGE_CONFLICT');
    const bytes = Uint8Array.from(atob(input.data), (char) => char.charCodeAt(0));
    if (!bytes.length || frame.size + bytes.length > 15 * 1024 * 1024)
      throw new Error('CREATIVE_FRAME_SIZE_INVALID');
    frame.chunks.push(bytes);
    frame.size += bytes.length;
    return JSON.stringify({ state: 'STAGED', scene: input.scene, size: frame.size });
  }
  if (input.action === 'start-poll') {
    const receipt = state.operations.get(input.operationId);
    if (receipt?.conversationId === 'heartbeat') {
      return JSON.stringify({
        ...receipt,
        conversationId: '',
        projectUrl: '',
        transportPlaceholder: 'heartbeat',
      });
    }
    return JSON.stringify(receipt || { state: 'UNKNOWN', error: 'SESSION_STATE_LOST' });
  }
  // Amazon republishes this bundle under a fresh build hash on every deploy, so the
  // hash is matched by shape; an unexpected SDK surface still fails closed.
  const sdkUrl = () =>
    performance
      .getEntriesByType('resource')
      .map((entry) => entry.name)
      .find((url) => /\/utils-[\w-]+\.js(\?|#|$)/.test(url));
  // A freshly opened studio tab can still auto-reload while its module graph settles, and a
  // reload drops the whole frame buffer. Callers confirm the shell is stable before spending
  // minutes pushing chunks into it, so a lost page never costs a re-upload of every frame.
  if (input.action === 'await-ready') {
    // A full resource buffer means the shell loaded long ago; the bundle entry may have been
    // evicted since, which still proves it settled, so a saturated buffer counts as ready.
    const settled = () =>
      Boolean(sdkUrl()) || performance.getEntriesByType('resource').length >= 200;
    const deadline = Date.now() + (input.waitMs || 60000);
    while (!settled() && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    const module = sdkUrl();
    return JSON.stringify({
      ready: settled(),
      module: module || '',
      settledBySaturatedBuffer: !module && settled(),
      url: location.href,
      origin: location.origin,
      entityId: meta('entityId') || '',
    });
  }
  // The studio shell paints before its module graph finishes; a missing bundle here means
  // "not loaded yet", so wait for it instead of reporting the version as unsupported.
  let moduleUrl = sdkUrl();
  for (let waited = 0; !moduleUrl && waited < 90000; waited += 3000) {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    moduleUrl = sdkUrl();
  }
  if (!moduleUrl) throw new Error('CREATIVE_SDK_VERSION_UNVERIFIED');
  const sdk = await import(moduleUrl);
  const surface = Object.values(sdk).find(
    (value) =>
      value &&
      typeof value.fetchConversation === 'function' &&
      typeof value.listUploadedAndCollectedAssets === 'function' &&
      typeof value.constructor === 'function' &&
      value.constructor !== Object,
  );
  if (!surface) throw new Error('CREATIVE_SDK_SHAPE_CHANGED');
  const client = new surface.constructor();
  client.suppressReloadOnNetworkError = true;
  const retryStrategy = await client.client.config.retryStrategy();
  retryStrategy.maxAttemptsProvider = async () => 1;
  const entityId = meta('globalAccountId') || meta('entityId');
  function start(operation) {
    if (!input.operationId) throw new Error('CREATIVE_OPERATION_ID_REQUIRED');
    if (state.operations.has(input.operationId)) return state.operations.get(input.operationId);
    if ([...state.operations.values()].some((item) => item.state !== 'COMPLETE'))
      throw new Error('CREATIVE_PREVIOUS_SUBMISSION_UNRESOLVED');
    if (!['GENERATE', 'MANUAL'].includes(input.mode)) throw new Error('CREATIVE_READ_ONLY_MODE');
    const receipt = { state: 'RUNNING', action: input.action, startedAt: new Date().toISOString() };
    state.operations.set(input.operationId, receipt);
    operation(receipt)
      .then((result) => {
        receipt.result = result;
        receipt.state = 'COMPLETE';
        receipt.finishedAt = new Date().toISOString();
      })
      .catch((error) => {
        receipt.state = 'UNKNOWN';
        receipt.error = String(error.message).replace(/https?:\/\/\S+/g, '[url]');
      });
    return receipt;
  }
  async function readImage(assetId, expectedHash) {
    const assets = await client.listUploadedAndCollectedAssets([assetId], entityId, false);
    const asset = assets.find((item) => item.assetId === assetId);
    // The observed SDK deliberately drops assetType from this response.
    if (!['READY_TO_READ', 'READY_TO_QUERY'].includes(asset?.status) || !asset.url)
      throw new Error('CREATIVE_IMAGE_NOT_READY');
    const response = await fetch(asset.url);
    if (!response.ok) throw new Error(`CREATIVE_IMAGE_HTTP_${response.status}`);
    const blob = await response.blob();
    if ((await hash(await blob.arrayBuffer())) !== expectedHash)
      throw new Error('CREATIVE_REMOTE_FRAME_HASH_MISMATCH');
    const bitmap = await createImageBitmap(blob);
    const dimensions = { width: bitmap.width, height: bitmap.height };
    bitmap.close();
    if (!dimensions.width || !dimensions.height) throw new Error('CREATIVE_IMAGE_DECODE_FAILED');
    return dimensions;
  }
  if (input.action === 'adopt-frames') {
    // 上一轮已经上传过的九张首帧：页面被换过后内存缓冲没了，但平台资产还在。
    // 按 assetId 校验并登记回本页状态，后续 start-conversation 直接引用，不重传字节。
    const frames = input.frames;
    if (!Array.isArray(frames) || frames.length !== 9)
      throw new Error('CREATIVE_NINE_APPROVED_FRAMES_REQUIRED');
    const seen = new Set();
    for (const item of frames) {
      if (!item || !/^scene0[1-9]$/.test(item.scene) || seen.has(item.scene))
        throw new Error('CREATIVE_FRAME_ORDER_OR_QUALITY_INVALID');
      if (!/^[a-f0-9]{64}$/.test(item.sha256 || '') || !item.assetId)
        throw new Error('CREATIVE_FRAME_IDENTITY_INVALID');
      const assets = await client.listUploadedAndCollectedAssets([item.assetId], entityId, false);
      const asset = assets.find((entry) => entry.assetId === item.assetId);
      if (!asset || !['READY_TO_READ', 'READY_TO_QUERY'].includes(asset.status) || !asset.url)
        throw new Error(`CREATIVE_ADOPTED_FRAME_NOT_READY:${item.scene}`);
      state.frames.set(item.scene, {
        sha256: item.sha256,
        assetId: item.assetId,
        chunks: [],
        size: 0,
      });
      seen.add(item.scene);
    }
    return JSON.stringify({
      state: 'ADOPTED',
      frames: frames.map((item) => ({ scene: item.scene, assetId: item.assetId })),
    });
  }
  if (input.action === 'upload-frame') {
    if (existing) {
      const response = await fetch('/creative-studio/api/genaihub/user', {
        credentials: 'same-origin',
        headers: {
          'anti-csrftoken-a2z': meta('anti-csrftoken-a2z'),
          'Amazon-Advertising-EntityId': entityId,
        },
      });
      if (!response.ok) throw new Error(`CREATIVE_USER_HTTP_${response.status}`);
      const user = await response.json();
      const conversation = await client.fetchConversation(
        input.conversationId,
        user.alias,
        entityId,
      );
      if (conversation.conversationId !== input.conversationId)
        throw new Error('CREATIVE_CONVERSATION_MISMATCH');
      let projectId = '';
      for (const message of conversation.messages || []) {
        const item = message.kwargs || message;
        const blocks = Array.isArray(item.messageContent)
          ? item.messageContent
          : [{ text: item.messageContent }];
        for (const block of blocks) {
          try {
            const parsed = JSON.parse(block.text);
            if (parsed.project_artifacts)
              projectId = parsed.project_artifacts.metadata?.project_id || '';
          } catch {
            /* Ordinary conversation text does not bind a project. */
          }
        }
      }
      if (projectId !== input.projectId) throw new Error('CREATIVE_PROJECT_MISMATCH');
      if (typeof client.uploadAsset !== 'function') throw new Error('CREATIVE_UPLOAD_UNAVAILABLE');
    }
    return JSON.stringify(
      start(async (receipt) => {
        const frame = state.frames.get(input.scene);
        if (!frame || frame.sha256 !== input.sha256 || frame.assetId)
          throw new Error('CREATIVE_FRAME_NOT_STAGED');
        const file = new File(frame.chunks, `${input.scene}-${input.sha256.slice(0, 12)}.png`, {
          type: 'image/png',
        });
        if ((await hash(await file.arrayBuffer())) !== input.sha256)
          throw new Error('CREATIVE_FRAME_HASH_MISMATCH');
        const decoded = await createImageBitmap(file);
        decoded.close();
        receipt.assetId = await client.uploadAsset(entityId, file.name, input.taskId, file);
        frame.assetId = receipt.assetId;
        frame.chunks = [];
        return { scene: input.scene, sha256: input.sha256, assetId: frame.assetId };
      }),
    );
  }
  if (input.action === 'start-conversation') {
    if (state.conversationId || !input.noSubmissionVerified || !input.noSubmissionEvidence)
      throw new Error('CREATIVE_NEW_CONVERSATION_NOT_AUTHORIZED');
    if (!input.message || input.frames?.length !== 9)
      throw new Error('CREATIVE_NINE_APPROVED_FRAMES_REQUIRED');
    if (new Set(input.frames.map((frame) => frame.assetId)).size !== 9)
      throw new Error('CREATIVE_DUPLICATE_FRAME_ASSET');
    const images = [];
    for (let index = 0; index < 9; index++) {
      const expected = input.frames[index];
      if (expected.scene !== `scene0${index + 1}` || expected.frameStatus !== 'PASS')
        throw new Error('CREATIVE_FRAME_ORDER_OR_QUALITY_INVALID');
      const saved = state.frames.get(expected.scene);
      if (!saved?.assetId || saved.assetId !== expected.assetId || saved.sha256 !== expected.sha256)
        throw new Error('CREATIVE_FRAME_BINDING_MISMATCH');
      await readImage(saved.assetId, saved.sha256);
      images.push({ type: 'image', source: { type: 'asset_id', asset_id: saved.assetId } });
    }
    // The platform can reorder its image captions. Bind scene numbers to verified asset IDs
    // in the actual message instead of asking the model to reconstruct attachment order.
    const submittedMessage =
      input.message +
      '\n\nAuthoritative first-frame mapping (use asset IDs, not caption or display order):\n' +
      input.frames.map((frame) => `${frame.scene}: ${frame.assetId}`).join('\n');
    const userResponse = await fetch('/creative-studio/api/genaihub/user', {
      credentials: 'same-origin',
      headers: {
        'anti-csrftoken-a2z': meta('anti-csrftoken-a2z'),
        'Amazon-Advertising-EntityId': entityId,
      },
    });
    if (!userResponse.ok) throw new Error(`CREATIVE_USER_HTTP_${userResponse.status}`);
    const user = await userResponse.json();
    return JSON.stringify(
      start(async (receipt) => {
        // The site's own new-chat request omits conversationId. The response assigns it.
        const response = await client.sendMessage({
          messageContent: [{ type: 'text', text: submittedMessage }, ...images],
          userId: user.alias,
          entityId,
          locale: 'en-US',
        });
        receipt.acceptedAt = new Date().toISOString();
        function bindConversation(id) {
          if (!id || id === 'heartbeat') return;
          state.conversationId = id;
          receipt.conversationId = id;
          receipt.projectUrl = `${location.origin}/creative-studio/creative-agent?conversationId=${encodeURIComponent(id)}`;
        }
        bindConversation(response.conversationId);
        receipt.events = [];
        for await (const event of response.events) {
          const item = event.peggyResponseEvent?.kwargs || event.peggyResponseEvent;
          if (!item) continue;
          bindConversation(event.peggyResponseEvent.responseMetadata?.connectionId);
          if (item.responseMetadata?.stopReason)
            receipt.events.push({ stopReason: item.responseMetadata.stopReason });
        }
        if (!receipt.conversationId) throw new Error('CREATIVE_CONVERSATION_ID_UNRESOLVED');
        const saved = await client.fetchConversation(receipt.conversationId, user.alias, entityId);
        let projectId;
        let messageFound = false;
        for (const message of saved.messages || []) {
          const item = message.kwargs || message;
          const blocks = Array.isArray(item.messageContent)
            ? item.messageContent
            : [{ text: item.messageContent }];
          for (const block of blocks) {
            if (block.text === submittedMessage && item.type === 'human') messageFound = true;
            try {
              const project = JSON.parse(block.text).project_artifacts;
              if (project?.metadata?.project_id) projectId = project.metadata.project_id;
            } catch {
              // Ordinary message text is not a project snapshot.
            }
          }
        }
        if (!messageFound) throw new Error('CREATIVE_START_NOT_CONFIRMED_IN_SAVED_HISTORY');
        return { conversationId: receipt.conversationId, projectId, messageFound };
      }),
    );
  }
  throw new Error('CREATIVE_START_ACTION_UNSUPPORTED');
}
