function creativeRenderState(project, remoteAssets, verifiedSources, captions = [], audioMix = {}) {
  const fps = project.storyboard.settings.frame_rate;
  const [width, height] = project.storyboard.settings.resolution.split('x').map(Number);
  if (!(fps > 0 && width > 0 && height > 0)) throw new Error('CREATIVE_FORMAT_INVALID');
  const items = {};
  const assets = {};
  const videoItems = [];
  const textItems = [];
  const audioItems = [];
  let position = 0;
  const videoStore = project.asset_collection.video_store;
  const slots = Object.values(project.storyboard.slots).sort((a, b) => a.slot_index - b.slot_index);
  for (const slot of slots) {
    const scene = project.scene_collection.scene_store[slot.chosen_scene_id];
    const chosenId = scene.chosen_assets.Video[0].id;
    const chosen = videoStore[chosenId];
    const sourceId =
      chosen.source?.source_type === 'Overlay' ? chosen.source.background_asset_id : chosenId;
    const verified = verifiedSources[sourceId];
    if (!verified || verified.width !== width || verified.height !== height) {
      throw new Error('CREATIVE_SOURCE_METADATA_UNVERIFIED');
    }
    const duration = chosen.trimmed_duration_seconds ?? scene.duration;
    if (!(duration >= 5 && duration <= verified.duration))
      throw new Error('CREATIVE_DURATION_INVALID');
    const frames = Math.round(duration * fps);
    const videoId = `video-${slot.slot_index}`;
    const remote = remoteAssets.get(sourceId);
    if (!remote?.url || remote.status !== 'READY_TO_READ')
      throw new Error('CREATIVE_SOURCE_NOT_READY');
    assets[sourceId] = {
      id: sourceId,
      type: 'video',
      remoteUrl: remote.url,
      width,
      height,
      durationInSeconds: verified.duration,
      hasAudioTrack: false,
    };
    items[videoId] = {
      id: videoId,
      type: 'video',
      assetId: sourceId,
      from: position,
      durationInFrames: frames,
      left: captions.length ? width * 0.05 : 0,
      top: 0,
      width: captions.length ? width * 0.9 : width,
      height: captions.length ? height * 0.9 : height,
      videoStartFromInSeconds: chosen.start_offset_seconds ?? 0,
      decibelAdjustment: -100,
      playbackRate: 1,
      fadeInDurationInSeconds: 0,
      fadeOutDurationInSeconds: 0,
    };
    videoItems.push(videoId);
    const caption = captions.find((item) => item.scene === slot.slot_index);
    const overlays = caption
      ? [
          {
            overlay_type: 'ProceduralText',
            text_headline: caption.text,
            x_coordinate: 0.05,
            y_coordinate: 0.923,
            font_size: 48 / 1080,
            font_color: '#12283D',
            font_weight: 'bold',
          },
          ...(caption.cta
            ? [
                {
                  overlay_type: 'ProceduralText',
                  text_headline: caption.cta,
                  x_coordinate: 0.7,
                  y_coordinate: 0.935,
                  font_size: 34 / 1080,
                  font_color: '#12283D',
                },
              ]
            : []),
        ]
      : chosen.source?.overlay_elements || [];
    for (const [index, overlay] of overlays.entries()) {
      if (overlay.overlay_type !== 'ProceduralText')
        throw new Error('CREATIVE_OVERLAY_TYPE_UNSUPPORTED');
      const id = `text-${slot.slot_index}-${index}`;
      const start = overlay.timing?.start ?? 0;
      const end = Math.min(overlay.timing?.end ?? frames, frames);
      const left = Math.round(overlay.x_coordinate * width);
      const top = Math.round(overlay.y_coordinate * height);
      const fontSize = Math.round(overlay.font_size * height);
      if (!(start >= 0 && end > start && fontSize > 0 && left >= 0 && top >= 0)) {
        throw new Error('CREATIVE_TEXT_GEOMETRY_INVALID');
      }
      items[id] = {
        id,
        type: 'text',
        from: position + start,
        durationInFrames: end - start,
        left,
        top,
        width: width - left - 48,
        height: fontSize * 1.3,
        text: overlay.text_headline,
        color: overlay.font_color || '#FFFFFF',
        align: ['left', 'center', 'right'].includes(overlay.justification)
          ? overlay.justification
          : 'left',
        fontFamily: 'Amazon Ember',
        fontSize,
        fontStyle: {
          weight: overlay.font_weight === 'bold' ? '700' : '400',
          variant: overlay.italic ? 'italic' : 'normal',
        },
        fadeInDurationInSeconds: 0.2,
        fadeOutDurationInSeconds: 0.2,
      };
      textItems.push(id);
    }
    position += frames;
  }
  const musicId = project.storyboard.settings.global_music_id;
  if (musicId) {
    const music = project.asset_collection.music_store[musicId];
    const remote = remoteAssets.get(musicId);
    if (!music || !remote?.url || !(music.duration >= position / fps)) {
      throw new Error('CREATIVE_MUSIC_UNVERIFIED');
    }
    assets[musicId] = {
      id: musicId,
      type: 'audio',
      remoteUrl: remote.url,
      durationInSeconds: music.duration,
    };
    const id = 'music';
    items[id] = {
      id,
      type: 'audio',
      assetId: musicId,
      from: 0,
      durationInFrames: position,
      audioStartFromInSeconds: music.trimmed_start_seconds ?? 0,
      decibelAdjustment: 20 * Math.log10(audioMix.volume ?? music.volume ?? 0.3),
      playbackRate: 1,
      audioFadeInDurationInSeconds: audioMix.fadeIn ?? music.fade_in_seconds ?? 0.5,
      audioFadeOutDurationInSeconds: audioMix.fadeOut ?? music.fade_out_seconds ?? 1.5,
    };
    audioItems.push(id);
  }
  const tracks = [
    { id: 'text', items: textItems, hidden: false, muted: false },
    { id: 'music', items: audioItems, hidden: false, muted: false },
    { id: 'video', items: videoItems, hidden: false, muted: true },
  ].filter((track) => track.items.length);
  return {
    undoableState: {
      tracks,
      items,
      assets,
      fps,
      compositionWidth: width,
      compositionHeight: height,
    },
  };
}
