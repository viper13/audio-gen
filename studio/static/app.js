(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    activeTab: "create",
    albums: [],
    selectedAlbumId: "all",
    collapsedAlbums: new Set(),
    releases: [],
    artists: {},
    selectedReleaseId: null,
    releaseArtMode: "icon",
    dkSheetCollapsed: false,
    selectedReleaseTier: "all",
    selectedReleaseLang: "all",
    analyses: [],
    selectedAnalysis: null,
    selectedFile: null,
    lyricsList: [],
    selectedLyrics: null,
    selectedLyricsFile: null,
    lyricsFilter: "all",
    lyricsActiveStem: "source",
    presets: [],
    tagGroups: [],
    models: null,
    job: null,
    analysisJob: null,
    lyricsJob: null,
    system: null,
    currentTrack: null, // { id, title, subtitle, audio_url, download_name, album_title, artist, versionKey, versions }
    playQueue: [],
    playQueueIndex: -1,
    autoPlayNext: localStorage.getItem("yue2_auto_play_next") !== "0",
    loopMode: localStorage.getItem("yue2_loop_mode") || "off", // "off" | "album" | "track"
    preferredPlatform: localStorage.getItem("yue2_preferred_platform") || "auto",
    selectedStateFilter: "all",
    openNoteEditors: new Set(),
    noteDrafts: {},
    selectedTrackVersion: {},
    waveformPeaks: null,
    modalSong: null,
    audioCtx: null,
  };

  function getHostPlatformTag() {
    if (state.system && state.system.platform_tag) return state.system.platform_tag;
    if (state.system && (state.system.backend === "torch" || (state.system.runtime && state.system.runtime.backend === "torch"))) {
      return "win";
    }
    return "mac";
  }

  function platformIcon(vkey) {
    if (vkey === "mac") return "🍎";
    if (vkey === "win") return "🪟";
    if (vkey === "linux") return "🐧";
    return "♫";
  }

  function platformLabel(vkey) {
    if (vkey === "mac") return "Mac";
    if (vkey === "win") return "Win";
    if (vkey === "linux") return "Linux";
    return "Orig";
  }

  function trackGroupKey(track) {
    const col = (track && track.collection) || "albums";
    return `${col}::${track.album_id}::${track.txt_stem || track.track_id}::${track.variant || ""}`;
  }

  const REVIEW_STATES = [
    { value: "", label: "— State —", shortIcon: "", cls: "state-none", badgeCls: "", cardCls: "" },
    { value: "bad", label: "✕ Bad", shortIcon: "✕", cls: "state-bad", badgeCls: "badge-state-bad", cardCls: "card-state-bad" },
    { value: "good", label: "✓ Good", shortIcon: "✓", cls: "state-good", badgeCls: "badge-state-good", cardCls: "card-state-good" },
    { value: "perfect", label: "★ Perfect", shortIcon: "★", cls: "state-perfect", badgeCls: "badge-state-perfect", cardCls: "card-state-perfect" },
    {
      value: "ready_for_release",
      label: "🚀 Ready for Release",
      shortIcon: "🚀",
      cls: "state-ready",
      badgeCls: "badge-state-ready",
      cardCls: "card-state-ready",
    },
  ];

  const RELEASE_ALBUM_STATES = [
    {
      value: "ready_for_release",
      label: "Ready for Release",
      cls: "release-state-ready",
      tabCls: "release-tab-ready",
    },
    {
      value: "release_in_progress",
      label: "Release in Progress",
      cls: "release-state-progress",
      tabCls: "release-tab-progress",
    },
    {
      value: "released",
      label: "Released",
      cls: "release-state-released",
      tabCls: "release-tab-released",
    },
  ];

  function normalizeReleaseAlbumState(val) {
    if (val === "release_in_progress" || val === "released") return val;
    return "ready_for_release";
  }

  function getReleaseAlbumStateMeta(val) {
    const norm = normalizeReleaseAlbumState(val);
    return RELEASE_ALBUM_STATES.find((s) => s.value === norm) || RELEASE_ALBUM_STATES[0];
  }

  function sortReleasesInPlace() {
    state.releases.sort((a, b) => {
      const aRel = normalizeReleaseAlbumState(a.review_state) === "released" ? 1 : 0;
      const bRel = normalizeReleaseAlbumState(b.review_state) === "released" ? 1 : 0;
      if (aRel !== bRel) return aRel - bRel;
      const aOrder = a.sort_order != null ? Number(a.sort_order) : 999;
      const bOrder = b.sort_order != null ? Number(b.sort_order) : 999;
      if (aOrder !== bOrder) return aOrder - bOrder;
      return (Number(b.generated_ts) || 0) - (Number(a.generated_ts) || 0);
    });
  }

  function createReleaseStateSelectEl(currentState, titleText, onChange) {
    const sel = document.createElement("select");
    const norm = normalizeReleaseAlbumState(currentState);
    const meta = getReleaseAlbumStateMeta(norm);
    sel.className = `state-select release-state-select ${meta.cls}`;
    sel.title = titleText;
    RELEASE_ALBUM_STATES.forEach((optInfo) => {
      const o = document.createElement("option");
      o.value = optInfo.value;
      o.textContent = optInfo.label;
      sel.appendChild(o);
    });
    sel.value = norm;
    sel.addEventListener("click", (ev) => ev.stopPropagation());
    sel.addEventListener("mousedown", (ev) => ev.stopPropagation());
    sel.addEventListener("keydown", (ev) => ev.stopPropagation());
    sel.addEventListener("change", (ev) => {
      ev.stopPropagation();
      const nextMeta = getReleaseAlbumStateMeta(sel.value);
      sel.className = `state-select release-state-select ${nextMeta.cls}`;
      onChange(sel.value);
    });
    return sel;
  }

  async function saveReleaseReview(releaseId, patch) {
    try {
      const updated = await api(`/api/releases/${encodeURIComponent(releaseId)}/review`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
      const rel = state.releases.find((r) => r.id === releaseId);
      if (rel) {
        rel.review_state = updated.review_state || "";
        rel.review_state_label = updated.review_state_label || "";
        if (updated.review_notes !== undefined) rel.review_notes = updated.review_notes || "";
        rel.review_updated_at = updated.review_updated_at;
      }
      sortReleasesInPlace();
      renderReleaseView();
      if (patch.state !== undefined) {
        const meta = getReleaseAlbumStateMeta(updated.review_state);
        toast(`Marked release "${rel ? rel.title : releaseId}" as ${meta.label}`, "ok");
      }
      return updated;
    } catch (err) {
      toast(err.message, "error");
      return null;
    }
  }

  function getReviewStateMeta(val) {
    return REVIEW_STATES.find((s) => s.value === (val || "")) || REVIEW_STATES[0];
  }

  function recomputeAlbumReviewCounts(album) {
    const tracks = album.tracks || [];
    album.review_counts = {
      bad: tracks.filter((t) => t.review_state === "bad").length,
      good: tracks.filter((t) => t.review_state === "good").length,
      perfect: tracks.filter((t) => t.review_state === "perfect").length,
      ready_for_release: tracks.filter((t) => t.review_state === "ready_for_release").length,
      with_notes: tracks.filter((t) => Boolean(t.review_notes)).length,
    };
  }

  function createStateSelectEl(currentState, titleText, onChange) {
    const sel = document.createElement("select");
    const meta = getReviewStateMeta(currentState);
    sel.className = `state-select ${meta.cls}`;
    sel.title = titleText;
    REVIEW_STATES.forEach((optInfo) => {
      const o = document.createElement("option");
      o.value = optInfo.value;
      o.textContent = optInfo.label;
      sel.appendChild(o);
    });
    sel.value = currentState || "";
    sel.addEventListener("click", (ev) => ev.stopPropagation());
    sel.addEventListener("mousedown", (ev) => ev.stopPropagation());
    sel.addEventListener("keydown", (ev) => ev.stopPropagation());
    sel.addEventListener("change", (ev) => {
      ev.stopPropagation();
      const nextMeta = getReviewStateMeta(sel.value);
      sel.className = `state-select ${nextMeta.cls}`;
      onChange(sel.value);
    });
    return sel;
  }

  function createInlineNoteEditor({ editorKey, initialText, placeholder, onSave, onClose }) {
    const wrap = document.createElement("div");
    wrap.className = "inline-note-editor";
    wrap.addEventListener("click", (ev) => ev.stopPropagation());
    wrap.addEventListener("keydown", (ev) => ev.stopPropagation());

    const ta = document.createElement("textarea");
    ta.rows = 2;
    ta.dataset.editorKey = editorKey;
    ta.placeholder = placeholder;
    ta.value = state.noteDrafts[editorKey] !== undefined ? state.noteDrafts[editorKey] : initialText || "";
    ta.addEventListener("input", () => {
      state.noteDrafts[editorKey] = ta.value;
    });

    const footer = document.createElement("div");
    footer.className = "inline-note-actions";

    const hint = document.createElement("span");
    hint.className = "hint";
    hint.textContent = "Saved in album_review.json · Ctrl+Enter to save";

    const btns = document.createElement("div");
    btns.className = "inline-note-btns";

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "btn-secondary btn-compact";
    clearBtn.textContent = "Clear";
    clearBtn.addEventListener("click", async () => {
      state.noteDrafts[editorKey] = "";
      ta.value = "";
      await onSave("");
    });

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn-secondary btn-compact";
    cancelBtn.textContent = "Cancel";
    cancelBtn.addEventListener("click", () => {
      delete state.noteDrafts[editorKey];
      onClose();
    });

    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.className = "btn-primary btn-compact";
    saveBtn.textContent = "Save Note";
    saveBtn.addEventListener("click", async () => {
      await onSave(ta.value);
    });

    ta.addEventListener("keydown", async (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
        ev.preventDefault();
        await onSave(ta.value);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        delete state.noteDrafts[editorKey];
        onClose();
      }
    });

    btns.append(clearBtn, cancelBtn, saveBtn);
    footer.append(hint, btns);
    wrap.append(ta, footer);
    return wrap;
  }

  async function saveAlbumReview(albumId, patch) {
    try {
      const updated = await api(`/api/albums/${encodeURIComponent(albumId)}/review`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
      const alb = state.albums.find((a) => a.id === albumId);
      if (alb) {
        alb.review_state = updated.review_state || "";
        alb.review_state_label = updated.review_state_label || "";
        alb.review_notes = updated.review_notes || "";
        alb.review_updated_at = updated.review_updated_at;
      }
      if (patch.notes !== undefined) {
        const ek = `album:${albumId}`;
        delete state.noteDrafts[ek];
        state.openNoteEditors.delete(ek);
      }
      renderAlbumTabs();
      renderAlbumList();
      if (patch.state !== undefined) {
        toast(
          updated.review_state_label
            ? `Marked album "${alb ? alb.title : albumId}" as ${updated.review_state_label}`
            : `Cleared state on album "${alb ? alb.title : albumId}"`,
          "ok"
        );
      } else if (patch.notes !== undefined) {
        toast(updated.review_notes ? "Saved album update note" : "Cleared album note", "ok");
      }
      return updated;
    } catch (err) {
      toast(err.message, "error");
      return null;
    }
  }

  async function saveTrackReview(albumId, reviewKey, patch, trackTitle = "", collection = "albums") {
    const apiCol = collection === "releases" ? "releases" : "albums";
    try {
      const updated = await api(
        `/api/${apiCol}/${encodeURIComponent(albumId)}/tracks/${encodeURIComponent(reviewKey)}/review`,
        {
          method: "PATCH",
          body: JSON.stringify(patch),
        }
      );
      const sourceArr = apiCol === "releases" ? state.releases : state.albums;
      const alb = sourceArr.find((a) => a.id === albumId);
      if (alb) {
        (alb.tracks || []).forEach((tr) => {
          const tKey = tr.review_key || tr.txt_stem || tr.track_id;
          if (tKey === updated.review_key || tKey === reviewKey) {
            tr.review_state = updated.review_state || "";
            tr.review_state_label = updated.review_state_label || "";
            tr.review_notes = updated.review_notes || "";
            tr.review_updated_at = updated.review_updated_at;
          }
        });
        recomputeAlbumReviewCounts(alb);
      }
      if (
        state.modalSong &&
        state.modalSong.album_id === albumId &&
        (state.modalSong.collection || "albums") === apiCol
      ) {
        const mKey = state.modalSong.review_key || state.modalSong.txt_stem || state.modalSong.track_id;
        if (mKey === updated.review_key || mKey === reviewKey) {
          state.modalSong.review_state = updated.review_state || "";
          state.modalSong.review_notes = updated.review_notes || "";
        }
      }
      if (patch.notes !== undefined) {
        const ek = `${apiCol}-track:${albumId}/${reviewKey}`;
        const legacyEk = `track:${albumId}/${reviewKey}`;
        delete state.noteDrafts[ek];
        delete state.noteDrafts[legacyEk];
        state.openNoteEditors.delete(ek);
        state.openNoteEditors.delete(legacyEk);
      }
      if (apiCol === "releases") {
        renderReleaseView();
      } else {
        renderAlbumList();
      }
      const dispName = trackTitle || reviewKey;
      if (patch.state !== undefined && patch.notes === undefined) {
        toast(
          updated.review_state_label
            ? `Marked "${dispName}" as ${updated.review_state_label}`
            : `Cleared mark on "${dispName}"`,
          "ok"
        );
      } else if (patch.notes !== undefined) {
        toast(updated.review_notes ? `Saved update note for "${dispName}"` : `Cleared note for "${dispName}"`, "ok");
      }
      return updated;
    } catch (err) {
      toast(err.message, "error");
      return null;
    }
  }

  function clearPlayerIfMatching(albumId, reviewKey = null) {
    if (!state.currentTrack || state.currentTrack.album_id !== albumId) return;
    if (reviewKey) {
      const raw = state.currentTrack.rawTrack || {};
      const curKey = raw.review_key || raw.txt_stem || raw.track_id;
      if (curKey !== reviewKey) return;
    }
    audioEl.pause();
    audioEl.removeAttribute("src");
    state.currentTrack = null;
    state.playQueue = [];
    state.playQueueIndex = -1;
    $("playerBar").classList.add("hidden");
  }

  async function moveSongToTarget(albumId, reviewKey, targetAlbum, trackTitle = "") {
    if (!albumId || !reviewKey || albumId === targetAlbum) return;
    try {
      clearPlayerIfMatching(albumId, reviewKey);
      const res = await api(
        `/api/albums/${encodeURIComponent(albumId)}/tracks/${encodeURIComponent(reviewKey)}/move`,
        {
          method: "POST",
          body: JSON.stringify({ target_album: targetAlbum }),
        }
      );
      $("detailModal").classList.add("hidden");
      await refreshAlbums();
      toast(`Moved "${trackTitle || res.title || reviewKey}" → ${targetAlbum}/`, "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function removeSongFromAlbum(albumId, reviewKey, trackTitle = "") {
    if (!albumId || !reviewKey) return;
    const label = trackTitle || reviewKey;
    if (!confirm(`Remove song "${label}" and its files from albums/${albumId}?`)) return;
    try {
      clearPlayerIfMatching(albumId, reviewKey);
      await api(`/api/albums/${encodeURIComponent(albumId)}/tracks/${encodeURIComponent(reviewKey)}`, {
        method: "DELETE",
      });
      $("detailModal").classList.add("hidden");
      await refreshAlbums();
      toast(`Removed "${label}" from albums/${albumId}`, "info");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function wipeSongInAlbum(albumId, reviewKey, trackTitle = "") {
    if (!albumId || !reviewKey) return;
    const label = trackTitle || reviewKey;
    if (
      !confirm(
        `Wipe generated melody & audio for "${label}"?\n\nAll results of the previous generation (MP3, FLAC, ABC score, sidecar, outputs & mark/notes) will be removed while keeping the .txt prompt so you can regenerate from zero.`
      )
    ) {
      return;
    }
    try {
      clearPlayerIfMatching(albumId, reviewKey);
      const res = await api(`/api/albums/${encodeURIComponent(albumId)}/tracks/${encodeURIComponent(reviewKey)}/wipe`, {
        method: "POST",
        body: JSON.stringify({ clear_notes: true }),
      });
      $("detailModal").classList.add("hidden");
      state.collapsedAlbums.delete(albumId);
      await refreshAlbums();
      if (res && res.draft_track_id) {
        requestAnimationFrame(() => {
          const sel = `.song-card[data-track-key="${CSS.escape(`album:${albumId}/${res.draft_track_id}`)}"]`;
          const draftCard = document.querySelector(sel);
          if (draftCard) {
            draftCard.scrollIntoView({ block: "nearest", behavior: "smooth" });
          }
        });
      }
      toast(`Wiped "${label}" — click ⚡ Generate to regenerate from zero`, "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function triggerSingleDraftGeneration(albumId, reviewKey, trackTitle = "") {
    if (!albumId || !reviewKey) return;
    const desiredPrecision = $("precisionSelect") ? $("precisionSelect").value : null;
    try {
      const resp = await api(
        `/api/albums/${encodeURIComponent(albumId)}/tracks/${encodeURIComponent(reviewKey)}/generate`,
        {
          method: "POST",
          body: JSON.stringify({ precision: desiredPrecision }),
        }
      );
      if (resp.track) {
        const tr = resp.track;
        applyPreset(
          {
            name: tr.title,
            title: tr.title,
            style: tr.style,
            lyrics: tr.lyrics,
            cot: tr.cot,
            ode_steps: tr.ode_steps,
            max_tokens: tr.max_tokens,
            precision: tr.precision,
            instrumental: tr.instrumental,
            seed: tr.seed,
            abc: tr.abc || "",
            album_id: tr.album_id,
            track_stem: tr.track_stem,
          },
          true
        );
      }
      if (resp.job) {
        renderJob(resp.job);
      }
      $("detailModal").classList.add("hidden");
      syncBatchButtons();
      syncStatusAreaVisibility();
      window.scrollTo({ top: 0, behavior: "smooth" });
      const trInfo = resp.track || {};
      toast(
        `Started generating "${trInfo.title || trackTitle || reviewKey}" (_${trInfo.platform || getHostPlatformTag()})`,
        "ok"
      );
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function moveAlbumToTarget(album, targetAlbum) {
    if (!album || !album.id || album.id === targetAlbum) return;
    const count = album.track_count || (album.tracks ? album.tracks.length : 0);
    if (
      !confirm(
        `Move all ${count} track(s) from "${album.title}" (albums/${album.id}) into ${targetAlbum}/?`
      )
    ) {
      return;
    }
    try {
      clearPlayerIfMatching(album.id);
      const res = await api(`/api/albums/${encodeURIComponent(album.id)}/move`, {
        method: "POST",
        body: JSON.stringify({ target_album: targetAlbum }),
      });
      if (state.selectedAlbumId === album.id) {
        state.selectedAlbumId = null;
      }
      await refreshAlbums();
      toast(
        `Moved ${res.moved_track_count} track(s) from "${album.title}" → ${targetAlbum}/`,
        "ok"
      );
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function removeEntireAlbum(album) {
    if (!album || !album.id) return;
    const count = album.track_count || (album.tracks ? album.tracks.length : 0);
    if (
      !confirm(
        `Delete album "${album.title}" (albums/${album.id}) and all ${count} track(s) permanently?`
      )
    ) {
      return;
    }
    try {
      clearPlayerIfMatching(album.id);
      await api(`/api/albums/${encodeURIComponent(album.id)}`, { method: "DELETE" });
      if (state.selectedAlbumId === album.id) {
        state.selectedAlbumId = "all";
      }
      await refreshAlbums();
      toast(`Removed album "${album.title}" (albums/${album.id})`, "info");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function getCounterpartAction(track) {
    if (!track || track.has_audio === false) return null;
    const versions = track.versions || {};
    const hasMac = Boolean(versions.mac);
    const hasWin = Boolean(versions.win);
    if (hasMac === hasWin) return null; // Either both exist or neither exists

    const sourcePlat = hasWin ? "win" : "mac";
    const missingPlat = hasWin ? "mac" : "win";
    const sourceVer = versions[sourcePlat];
    if (!sourceVer || !sourceVer.track_id) return null;

    const hostPlat = getHostPlatformTag();
    const onTargetHost = hostPlat === missingPlat;
    const gpuBusy = Boolean(
      (state.job && state.job.status === "running") ||
        (state.analysisJob && state.analysisJob.status === "running")
    );
    const modelsReady = Boolean(state.models && state.models.ready);
    const enabled = onTargetHost && !gpuBusy && modelsReady;

    const targetLbl = platformLabel(missingPlat);
    const sourceLbl = platformLabel(sourcePlat);
    const targetIcon = platformIcon(missingPlat);
    const requiredOsName = missingPlat === "mac" ? "macOS (Apple Silicon)" : "Windows (CUDA)";

    let label = `⚡ ${targetIcon} Generate ${targetLbl} (from ${sourceLbl})`;
    let tooltip = `Generate _${missingPlat} version on ${targetLbl} using the exact ${sourceLbl} melody${sourceVer.has_abc ? " (.abc)" : ""}, seed & parameters`;

    if (!onTargetHost) {
      label = `${targetIcon} Generate ${targetLbl} (from ${sourceLbl})`;
      tooltip = `Only active on ${requiredOsName} — current service is running on ${platformLabel(hostPlat)}`;
    } else if (gpuBusy) {
      label = `⏳ ${targetIcon} Generate ${targetLbl} (GPU Busy)`;
      tooltip = "Wait for the current GPU job to finish first";
    } else if (!modelsReady) {
      label = `${targetIcon} Generate ${targetLabelName(missingPlat)} (Weights Needed)`;
      tooltip = "Download YuE2-3B weights first";
    }

    return {
      sourcePlat,
      missingPlat,
      sourceVer,
      onTargetHost,
      enabled,
      label,
      tooltip,
    };
  }

  function targetLabelName(pkey) {
    return platformLabel(pkey);
  }

  async function triggerCounterpartGeneration(albumId, sourceTrackId, collection = "albums") {
    if (!albumId || !sourceTrackId) return;
    const apiCol = collection === "releases" ? "releases" : "albums";
    const desiredPrecision = $("precisionSelect") ? $("precisionSelect").value : null;
    try {
      const resp = await api(`/api/${apiCol}/${encodeURIComponent(albumId)}/generate-counterpart`, {
        method: "POST",
        body: JSON.stringify({
          source_track_id: sourceTrackId,
          precision: desiredPrecision,
        }),
      });
      if (resp.counterpart) {
        const cp = resp.counterpart;
        applyPreset(
          {
            name: cp.title,
            title: cp.title,
            style: cp.style,
            lyrics: cp.lyrics,
            cot: cp.cot,
            ode_steps: cp.ode_steps,
            max_tokens: cp.max_tokens,
            precision: cp.precision,
            instrumental: cp.instrumental,
            seed: cp.seed,
            abc: cp.abc || "",
            album_id: cp.album_id,
            track_stem: cp.track_stem,
          },
          true
        );
      }
      if (resp.job) {
        renderJob(resp.job);
      }
      $("detailModal").classList.add("hidden");
      syncStatusAreaVisibility();
      window.scrollTo({ top: 0, behavior: "smooth" });
      const cpInfo = resp.counterpart || {};
      toast(
        `Started _${cpInfo.target_platform || getHostPlatformTag()} generation from ${platformLabel(cpInfo.source_platform || "")} melody & settings`,
        "ok"
      );
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function computeMissingCountForScope(albumId = "all") {
    if (!state.albums || !state.albums.length) return 0;
    if (albumId && albumId !== "all") {
      const alb = state.albums.find((a) => a.id === albumId);
      return alb ? Number(alb.missing_for_host_count || 0) : 0;
    }
    return state.albums.reduce((sum, a) => sum + Number(a.missing_for_host_count || 0), 0);
  }

  function syncBatchButtons() {
    const btn = $("generateAllMissingBtn");
    if (!btn) return;
    const scopeId = state.selectedAlbumId || "all";
    const missingCount = computeMissingCountForScope(scopeId);
    const jobRunning = Boolean(state.job && state.job.status === "running");
    const batchActive = Boolean(jobRunning && state.job.batch && state.job.batch.active);
    const analysisRunning = Boolean(state.analysisJob && state.analysisJob.status === "running");
    const modelsReady = Boolean(state.models && state.models.ready);
    const plat = getHostPlatformTag();
    const icon = platformIcon(plat);
    const lbl = platformLabel(plat);

    if (missingCount <= 0 && !batchActive) {
      btn.classList.add("hidden");
      return;
    }
    btn.classList.remove("hidden");

    if (batchActive) {
      const b = state.job.batch;
      btn.disabled = true;
      btn.textContent = `⏳ Batch ${b.current_index}/${b.total} (_${plat})`;
      btn.title = "Sequential batch queue is currently running";
    } else if (jobRunning || analysisRunning) {
      btn.disabled = true;
      btn.textContent = `⚡ ${icon} Generate Missing (${missingCount})`;
      btn.title = "Wait for current GPU job to finish first";
    } else if (!modelsReady) {
      btn.disabled = true;
      btn.textContent = `⚡ ${icon} Generate Missing (${missingCount})`;
      btn.title = "Download YuE2-3B weights first";
    } else {
      btn.disabled = false;
      if (scopeId !== "all") {
        btn.textContent = `⚡ ${icon} Generate Album Missing (${missingCount})`;
        btn.title = `Sequentially generate all ${missingCount} ungenerated _${plat} track(s) in this album`;
      } else {
        btn.textContent = `⚡ ${icon} Generate All Missing (${missingCount})`;
        btn.title = `Sequentially generate all ${missingCount} ungenerated _${plat} track(s) across all albums`;
      }
    }
  }

  async function triggerBatchGenerateMissing(albumId = null) {
    const desiredPrecision = $("precisionSelect") ? $("precisionSelect").value : null;
    try {
      const resp = await api("/api/albums/generate-missing", {
        method: "POST",
        body: JSON.stringify({
          album_id: albumId || null,
          precision: desiredPrecision,
        }),
      });
      if (resp.job) {
        renderJob(resp.job);
      }
      syncBatchButtons();
      syncStatusAreaVisibility();
      window.scrollTo({ top: 0, behavior: "smooth" });
      toast(
        `Queued ${resp.queued_count} ungenerated track(s) in a row for _${resp.platform || getHostPlatformTag()}`,
        "ok"
      );
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function resolveTrackVersion(track, explicitVerKey = null) {
    const versions = (track && track.versions) || {};
    if (explicitVerKey && versions[explicitVerKey]) return versions[explicitVerKey];
    const gkey = trackGroupKey(track);
    const manual = state.selectedTrackVersion[gkey];
    if (manual && versions[manual]) return versions[manual];
    if (state.preferredPlatform !== "auto" && versions[state.preferredPlatform]) {
      return versions[state.preferredPlatform];
    }
    if (track.active_version && versions[track.active_version]) {
      return versions[track.active_version];
    }
    const keys = Object.keys(versions);
    if (keys.length > 0) return versions[keys[0]];
    return {
      key: "default",
      platform: null,
      label: "Audio",
      track_id: track.track_id,
      audio_url: track.audio_url,
      flac_url: track.flac_url,
      has_flac_master: track.has_flac_master,
      flac_size_mb: track.flac_size_mb,
      detail_url: track.detail_url,
      format: track.format,
      sample_rate: track.sample_rate,
      audio_seconds: track.audio_seconds,
      file_size_mb: track.file_size_mb,
      has_abc: track.has_abc,
      generated_at: track.generated_at || track.created_at,
      generated_ts: track.generated_ts,
      abc: track.abc,
    };
  }

  function sanitizeStemPreview(raw, fallback = "track") {
    let s = String(raw || "")
      .trim()
      .replace(/\.(txt|mp3|flac|wav|m4a|ogg|opus)$/i, "")
      .replace(/[^A-Za-z0-9_-]+/g, "_")
      .replace(/_+/g, "_")
      .replace(/^[_-]+|[_-]+$/g, "");
    s = s.replace(/[_-](mac|macos|mlx|win|windows|cuda|linux)$/i, "").replace(/^[_-]+|[_-]+$/g, "");
    return (s.slice(0, 80) || fallback).replace(/^[_-]+|[_-]+$/g, "") || fallback;
  }

  function updateOutputPreview() {
    const badge = $("platformSuffixBadge");
    const preview = $("outputSuffixPreview");
    if (!badge || !preview) return;
    const plat = getHostPlatformTag();
    const icon = platformIcon(plat);
    badge.textContent = `${icon} _${plat}`;
    badge.className = `badge badge-platform mono plat-${plat}`;

    const albumId = $("targetAlbumSelect") ? $("targetAlbumSelect").value : "";
    const rawStem = ($("targetStemInput") && $("targetStemInput").value.trim()) || ($("songTitle") && $("songTitle").value.trim()) || "track";
    const cleanStem = sanitizeStemPreview(rawStem, "track");
    if (albumId) {
      preview.textContent = `albums/${albumId}/${cleanStem}_${plat}.mp3  (+ albums/flac/${albumId}/${cleanStem}_${plat}.flac)`;
    } else {
      const slug = cleanStem.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "track";
      preview.textContent = `outputs/<timestamp>-${slug}-${plat}-<id>/audio.flac`;
    }
  }

  function syncTargetAlbumOptions() {
    const sel = $("targetAlbumSelect");
    if (!sel) return;
    const current = sel.value;
    sel.innerHTML = `<option value="">Outputs folder only (.flac)</option>`;
    const hasGenerated = state.albums.some((a) => a.id === "generated");
    if (!hasGenerated) {
      const genOpt = document.createElement("option");
      genOpt.value = "generated";
      genOpt.textContent = "Generated (albums/generated)";
      sel.appendChild(genOpt);
    }
    state.albums.forEach((a) => {
      const opt = document.createElement("option");
      opt.value = a.id;
      opt.textContent = `${a.title} (albums/${a.id})`;
      sel.appendChild(opt);
    });
    state.releases.forEach((r) => {
      const opt = document.createElement("option");
      opt.value = `release/${r.id}`;
      opt.textContent = `🚀 Release: ${r.artist} — ${r.title} (albums/release/${r.id})`;
      sel.appendChild(opt);
    });
    if (current && Array.from(sel.options).some((o) => o.value === current)) {
      sel.value = current;
    }
    updateOutputPreview();
  }

  // --- Helpers ---
  function toast(msg, kind = "info") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("toastContainer").appendChild(el);
    setTimeout(() => el.remove(), 4000);
  }

  function fmtTime(sec) {
    if (!Number.isFinite(sec) || sec < 0) return "0:00";
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function fmtTimestamp(isoStr, includeSeconds = false) {
    if (!isoStr) return "—";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "—";
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    const min = String(d.getMinutes()).padStart(2, "0");
    if (!includeSeconds) return `${yyyy}-${mm}-${dd} ${hh}:${min}`;
    const sec = String(d.getSeconds()).padStart(2, "0");
    return `${yyyy}-${mm}-${dd} ${hh}:${min}:${sec}`;
  }

  async function api(url, opts = {}) {
    const isFormData = opts.body instanceof FormData;
    const headers = isFormData ? (opts.headers || {}) : { "Content-Type": "application/json", ...(opts.headers || {}) };
    const res = await fetch(url, { ...opts, headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  // --- Tab Switching & Shared Status Visibility ---
  function syncStatusAreaVisibility() {
    const area = $("studioStatusArea");
    if (!area) return;
    const setupVisible = Boolean($("modelSetupCard") && !$("modelSetupCard").classList.contains("hidden"));
    const jobVisible = Boolean($("jobPanel") && !$("jobPanel").classList.contains("hidden"));
    const jobRunning = Boolean(state.job && state.job.status === "running");
    const allowOnTab =
      state.activeTab === "create" ||
      state.activeTab === "albums" ||
      state.activeTab === "release" ||
      jobRunning;
    const showArea = allowOnTab && (setupVisible || jobVisible);
    area.classList.toggle("hidden", !showArea);
    area.classList.toggle("wide", state.activeTab !== "create");
  }

  function switchTab(tab) {
    const nextTab =
      tab === "albums" || tab === "release" || tab === "analyze" || tab === "lyrics" ? tab : "create";
    state.activeTab = nextTab;
    $("tabCreate").classList.toggle("active", nextTab === "create");
    if ($("tabAlbums")) $("tabAlbums").classList.toggle("active", nextTab === "albums");
    if ($("tabRelease")) $("tabRelease").classList.toggle("active", nextTab === "release");
    $("tabAnalyze").classList.toggle("active", nextTab === "analyze");
    if ($("tabLyrics")) $("tabLyrics").classList.toggle("active", nextTab === "lyrics");
    $("createView").classList.toggle("hidden", nextTab !== "create");
    if ($("albumsView")) $("albumsView").classList.toggle("hidden", nextTab !== "albums");
    if ($("releaseView")) $("releaseView").classList.toggle("hidden", nextTab !== "release");
    $("analyzeView").classList.toggle("hidden", nextTab !== "analyze");
    if ($("lyricsView")) $("lyricsView").classList.toggle("hidden", nextTab !== "lyrics");
    try {
      const targetUrl = nextTab === "create" ? window.location.pathname + window.location.search : `#${nextTab}`;
      window.history.replaceState(null, "", targetUrl);
    } catch (_) {}
    syncStatusAreaVisibility();
  }

  // --- System & Model UI ---
  function renderSystem(sys) {
    state.system = sys;
    const rt = sys.runtime || {};
    const mem = sys.memory || {};
    const an = sys.analysis || {};
    const isTorch = (sys.backend || rt.backend) === "torch";

    const brandTag = $("brandTag");
    if (brandTag) {
      brandTag.textContent = isTorch
        ? (rt.cuda ? "Win · CUDA · BF16" : "Win · PyTorch · CPU")
        : "Mac · MLX · 8-bit";
    }

    $("deviceLabel").textContent = rt.device_name || (isTorch ? "CUDA GPU" : "Apple Silicon");
    if (isTorch && mem.vram_total_gib != null) {
      const ramOverflowHint = rt.cuda_sysmem_fallback
        ? ` + System RAM spillover enabled (${mem.available_gib ?? "--"} / ${mem.total_gib ?? "--"} GB RAM free)`
        : ` (${mem.available_gib ?? "--"} / ${mem.total_gib ?? "--"} GB System RAM free)`;
      $("memoryLabel").textContent = `${mem.vram_available_gib ?? "--"} / ${mem.vram_total_gib} GB VRAM`;
      $("memoryPill").title = `GPU VRAM${ramOverflowHint}`;
    } else {
      $("memoryLabel").textContent = `${mem.available_gib ?? "--"} / ${mem.total_gib ?? "--"} GB free`;
    }

    const gpuOk = Boolean(rt.supported || rt.metal || rt.cuda);
    const dot = $("metalDot");
    dot.className = "dot " + (gpuOk ? (mem.low_memory_warning ? "dot-warn" : "dot-ok") : "dot-danger");
    $("lowMemNotice").classList.toggle("hidden", !mem.low_memory_warning);
    if (isTorch) {
      $("lowMemNotice").innerHTML = rt.cuda_sysmem_fallback
        ? "<strong>Low free GPU VRAM detected:</strong> Excess CUDA memory will automatically spill into System RAM (runs slower over PCIe; close other GPU apps for peak speed)."
        : "<strong>Low available GPU VRAM detected:</strong> Close other GPU-heavy apps before generating to keep headroom for the YuE2-3B CUDA pipeline.";
      const prec = $("precisionSelect");
      if (prec && !prec.dataset.torchConfigured) {
        prec.dataset.torchConfigured = "1";
        prec.innerHTML = `<option value="bf16" selected>BF16 Full Precision (CUDA · AR Offload)</option>`;
      }
    }

    const warn = $("analysisDepWarning");
    warn.classList.toggle("hidden", an.ready !== false);
    if (an.reason) {
      warn.innerHTML = `<strong>Unavailable on this backend:</strong> ${an.reason}`;
    }
    const lyr = sys.lyrics || {};
    const lyrWarn = $("lyricsDepWarning");
    if (lyrWarn) {
      lyrWarn.classList.toggle("hidden", lyr.ready !== false);
    }
    const prevHost = state._lastRenderedHostPlat;
    const nextHost = getHostPlatformTag();
    state._lastRenderedHostPlat = nextHost;
    if (prevHost !== nextHost && state.albums.length > 0) {
      renderAlbumList();
    }
    updateOutputPreview();
    syncAnalyzeButton();
    syncLyricsSubmitButton();
  }

  function renderModels(models) {
    state.models = models;
    const ready = Boolean(models.ready);
    const dl = models.download || {};
    const isDownloading = dl.status === "downloading";
    const expectedGb = models.expected_size_gib ?? 10.6;
    const isTorch = models.backend === "torch";

    if ($("setupCardTitle")) {
      $("setupCardTitle").textContent = isTorch ? "Download YuE2-3B CUDA Weights" : "Download YuE2-3B MLX Weights";
    }
    if ($("setupCardDesc")) {
      $("setupCardDesc").innerHTML = isTorch
        ? `Official PyTorch weights (<code>${models.repo_id || "m-a-p/YuE2-3B + m-a-p/YuE2-Vae"}</code>, ~${expectedGb} GB): BF16 YuE2-3B AR+NAR and 48kHz Oobleck VAE.`
        : `Pre-converted Apple Silicon weights (<code>${models.repo_id || "vanch007/mlx-Yue2-3B"}</code>, ~${expectedGb} GB): 8-bit AR, BF16 acoustic NAR, and 48kHz Oobleck VAE.`;
    }

    const dot = $("modelDot");
    const label = $("modelLabel");
    const topBtn = $("topDownloadBtn");
    const setupCard = $("modelSetupCard");

    if (ready) {
      dot.className = "dot dot-ok";
      label.textContent = `YuE2-3B Ready (${(models.available_precisions || []).join(", ")})`;
      topBtn.classList.add("hidden");
      setupCard.classList.add("hidden");
    } else if (isDownloading) {
      dot.className = "dot dot-warn";
      label.textContent = `Downloading ${dl.percent || 0}%`;
      topBtn.classList.add("hidden");
      setupCard.classList.remove("hidden");
      $("downloadModelBtn").disabled = true;
      $("downloadModelBtn").textContent = "Downloading...";
      $("downloadProgressWrap").classList.remove("hidden");
      $("downloadStatusText").textContent = dl.message || "Downloading weights...";
      $("downloadPctText").textContent = `${dl.percent || 0}%`;
      $("downloadProgressBar").style.width = `${dl.percent || 0}%`;
      $("downloadErrorText").classList.add("hidden");
    } else {
      dot.className = "dot dot-warn";
      label.textContent = "Model weights needed";
      topBtn.classList.remove("hidden");
      setupCard.classList.remove("hidden");
      $("downloadModelBtn").disabled = false;
      $("downloadModelBtn").textContent = `Download Weights (~${expectedGb} GB)`;
      if (dl.status === "failed" && dl.error) {
        $("downloadErrorText").textContent = dl.error;
        $("downloadErrorText").classList.remove("hidden");
      } else {
        $("downloadErrorText").classList.add("hidden");
      }
    }
    const prevReady = state._lastRenderedModelReady;
    state._lastRenderedModelReady = ready;
    if (prevReady !== ready && state.albums.length > 0) {
      renderAlbumList();
    }
    syncGenerateButton();
    syncStatusAreaVisibility();
  }

  async function triggerDownload() {
    try {
      const snap = await api("/api/models/download", { method: "POST" });
      renderModels(snap);
      toast("Started downloading YuE2-3B weights from Hugging Face.", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // --- Presets & Style Chips ---
  function renderPresetsAndTags(data) {
    state.presets = data.presets || [];
    state.tagGroups = data.tag_groups || [];

    const presetsRow = $("presetsRow");
    presetsRow.innerHTML = "";
    state.presets.forEach((p, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-btn";
      btn.innerHTML = `<span class="preset-badge">${p.badge}</span><span class="preset-name">${p.name}</span>`;
      btn.addEventListener("click", () => applyPreset(p));
      presetsRow.appendChild(btn);
      if (idx === 0) applyPreset(p, true);
    });

    const tagGroups = $("tagGroups");
    tagGroups.innerHTML = "";
    state.tagGroups.forEach((group) => {
      const wrap = document.createElement("div");
      wrap.className = "tag-group";
      const cat = document.createElement("div");
      cat.className = "tag-cat";
      cat.textContent = group.category;
      const chips = document.createElement("div");
      chips.className = "tag-chips";

      group.tags.forEach((tag) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "chip";
        chip.textContent = tag;
        chip.addEventListener("click", () => toggleStyleTag(tag));
        chips.appendChild(chip);
      });
      wrap.append(cat, chips);
      tagGroups.appendChild(wrap);
    });
    highlightActiveChips();
  }

  function applyPreset(p, silent = false) {
    $("songTitle").value = p.title || "";
    $("styleInput").value = p.style || "";
    $("lyricsInput").value = p.lyrics || "";
    $("cotSelect").value = p.cot || "melody";
    if (p.ode_steps) {
      const stepOpts = Array.from($("stepsSelect").options).map((o) => Number(o.value));
      const nearestStep = stepOpts.reduce((a, b) => (Math.abs(b - p.ode_steps) < Math.abs(a - p.ode_steps) ? b : a));
      $("stepsSelect").value = String(nearestStep);
    } else {
      $("stepsSelect").value = "8";
    }
    const precOpts = Array.from($("precisionSelect").options).map((o) => o.value);
    const desiredPrec = p.precision || "8bit";
    if (precOpts.includes(desiredPrec)) {
      $("precisionSelect").value = desiredPrec;
    } else if (precOpts.length > 0) {
      $("precisionSelect").value = precOpts[0];
    }
    if (p.max_tokens) {
      const opts = Array.from($("lengthSelect").options).map((o) => Number(o.value));
      const nearest = opts.reduce((a, b) => (Math.abs(b - p.max_tokens) < Math.abs(a - p.max_tokens) ? b : a));
      $("lengthSelect").value = String(nearest);
    }
    $("instrumentalToggle").checked = Boolean(p.instrumental);
    $("seedInput").value = p.seed != null && p.seed !== "" ? String(p.seed) : "";
    $("abcInput").value = p.abc || "";
    if ($("targetAlbumSelect")) {
      if (p.album_id && !Array.from($("targetAlbumSelect").options).some((o) => o.value === p.album_id)) {
        const dynOpt = document.createElement("option");
        dynOpt.value = p.album_id;
        dynOpt.textContent = `albums/${p.album_id}`;
        $("targetAlbumSelect").appendChild(dynOpt);
      }
      $("targetAlbumSelect").value = p.album_id || "";
    }
    if ($("targetStemInput")) {
      $("targetStemInput").value = p.track_stem || "";
    }
    if (p.abc || (p.seed != null && p.seed !== "")) $("advancedDrawer").open = true;
    highlightActiveChips();
    updateOutputPreview();
    if (!silent) toast(`Loaded: ${p.name}`, "ok");
  }

  async function loadAlbumTrackIntoStudio(trackOrDetail, asRemix = false) {
    try {
      const detail =
        trackOrDetail.lyrics !== undefined || trackOrDetail.concept !== undefined
          ? trackOrDetail
          : await api(trackOrDetail.detail_url);
      const baseTitle = detail.base_title || detail.title || "Untitled Track";
      const numPrefix =
        !asRemix && detail.track_num != null && !/^\d+\s*[—–\-:]/.test(baseTitle)
          ? `${String(detail.track_num).padStart(2, "0")} — `
          : "";
      const composerTitle = asRemix ? `${baseTitle} (Remix)` : `${numPrefix}${baseTitle}`;
      const baseStem = detail.txt_stem || sanitizeStemPreview(detail.track_id || baseTitle, "track");
      const targetStem = asRemix ? `${baseStem}_remix` : baseStem;
      const hostPlat = getHostPlatformTag();
      const anyTruncated = Boolean(
        detail.truncated || Object.values(detail.versions || {}).some((v) => v && v.truncated)
      );
      const effectiveMaxTokens = anyTruncated
        ? Math.max(detail.max_tokens || 9000, 9000)
        : detail.max_tokens || 9000;
      applyPreset(
        {
          name: `${detail.album_title ? detail.album_title + " · " : ""}${baseTitle} → _${hostPlat}`,
          title: composerTitle.slice(0, 120),
          style: detail.style || detail.genre || "",
          lyrics: detail.lyrics || "",
          cot: detail.cot || "melody",
          ode_steps: detail.ode_steps || 32,
          max_tokens: effectiveMaxTokens,
          precision: state.models && state.models.backend === "torch" ? "bf16" : "8bit",
          instrumental: Boolean(detail.instrumental),
          seed: detail.seed ?? null,
          abc: detail.abc || "",
          album_id: detail.target_album_id || detail.album_id || "",
          track_stem: targetStem,
        },
        true
      );
      switchTab("create");
      window.scrollTo({ top: 0, behavior: "smooth" });
      toast(`Loaded "${baseTitle}" into Create tab (→ _${hostPlat})`, "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function toggleStyleTag(tag) {
    const input = $("styleInput");
    const parts = input.value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const idx = parts.findIndex((s) => s.toLowerCase() === tag.toLowerCase());
    if (idx >= 0) parts.splice(idx, 1);
    else parts.push(tag);
    input.value = parts.join(", ");
    highlightActiveChips();
  }

  function highlightActiveChips() {
    const val = $("styleInput").value.toLowerCase();
    document.querySelectorAll("#tagGroups .chip").forEach((chip) => {
      chip.classList.toggle("active", val.includes(chip.textContent.toLowerCase()));
    });
  }

  // --- Generation Job UI ---
  const STEP_ORDER = ["loading", "planning", "semantic", "synthesis", "decoding"];

  function renderJob(job) {
    const wasRunning = Boolean(state.job && state.job.status === "running");
    state.job = job;
    const nowRunning = Boolean(job && job.status === "running");
    if (wasRunning !== nowRunning && state.albums.length > 0) {
      renderAlbumList();
    }
    const panel = $("jobPanel");

    if (!job || job.status === "idle") {
      panel.classList.add("hidden");
      syncGenerateButton();
      syncStatusAreaVisibility();
      return;
    }

    panel.classList.remove("hidden");
    $("jobTitle").textContent = job.title || "Generating Track";
    $("jobStageLabel").textContent = job.stage_label || job.status;
    $("jobElapsed").textContent = `${(job.elapsed_seconds ?? 0).toFixed(1)}s`;
    $("jobPct").textContent = `${job.overall_percent ?? 0}%`;
    $("jobProgressBar").style.width = `${job.overall_percent ?? 0}%`;

    const isRunning = job.status === "running";
    const batch = job.batch && job.batch.is_batch ? job.batch : null;
    const isBatchActive = Boolean(isRunning && batch && batch.active);

    $("jobEq").classList.toggle("paused", !isRunning);
    $("cancelJobBtn").classList.toggle("hidden", !isRunning);
    $("cancelJobBtn").textContent = isBatchActive ? "Stop Batch" : "Cancel";
    if ($("skipJobBtn")) {
      $("skipJobBtn").classList.toggle("hidden", !(isBatchActive && batch.remaining > 0));
    }

    const batchBanner = $("batchQueueBanner");
    if (batchBanner) {
      batchBanner.classList.toggle("hidden", !batch);
      if (batch) {
        $("batchProgressPill").textContent = batch.active
          ? `Queue ${batch.current_index} / ${batch.total}`
          : `Batch ${batch.completed} / ${batch.total}`;
        $("batchAlbumLabel").textContent = batch.current_album_title
          ? `${batch.current_album_title}`
          : batch.album_filter
          ? `albums/${batch.album_filter}`
          : "All Albums";
        const countBits = [`${batch.completed} done`];
        if (batch.skipped > 0) countBits.push(`${batch.skipped} skipped`);
        if (batch.failed > 0) countBits.push(`${batch.failed} failed`);
        if (batch.active && batch.remaining > 0) countBits.push(`${batch.remaining} queued`);
        $("batchCountsLabel").textContent = countBits.join(" · ");

        const upRow = $("batchUpcomingRow");
        if (batch.active && Array.isArray(batch.upcoming) && batch.upcoming.length > 0) {
          upRow.classList.remove("hidden");
          upRow.textContent = `Up next: ${batch.upcoming.join("  →  ")}`;
        } else {
          upRow.classList.add("hidden");
          upRow.textContent = "";
        }
      }
    }

    const parts = [];
    if (job.completed) {
      if (job.total) parts.push(`${job.completed}/${job.total} ${job.unit || ""}`.trim());
      else parts.push(`${job.completed} ${job.unit || ""}`.trim());
    }
    if (job.rate > 0 && job.unit === "tokens") parts.push(`${job.rate} tok/s`);
    if (job.estimated_audio_seconds) parts.push(`~${job.estimated_audio_seconds}s audio`);
    const jobPlat = (job.params && job.params.platform) || getHostPlatformTag();
    const gpuLabel = jobPlat === "win" ? "Windows CUDA GPU" : "macOS Apple Silicon GPU";
    $("jobDetailMetrics").textContent = parts.join(" · ") || (isRunning ? `Working on ${gpuLabel} (_${jobPlat})...` : job.status);

    const activeIdx = job.status === "completed" ? STEP_ORDER.length : STEP_ORDER.indexOf(job.stage);
    document.querySelectorAll("#jobStepper .step").forEach((el) => {
      const idx = STEP_ORDER.indexOf(el.dataset.step);
      el.classList.remove("done", "active");
      if (idx < activeIdx) el.classList.add("done");
      else if (idx === activeIdx && isRunning) el.classList.add("active");
    });

    const errEl = $("jobErrorBanner");
    if (job.status === "failed" && job.error) {
      errEl.textContent = job.error;
      errEl.classList.remove("hidden");
    } else if (batch && Array.isArray(batch.errors) && batch.errors.length > 0) {
      const latestErr = batch.errors[batch.errors.length - 1];
      errEl.textContent = `${batch.errors.length} track error(s) — latest (${latestErr.title}): ${latestErr.error}`;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }

    syncGenerateButton();
    syncAnalyzeButton();
    syncBatchButtons();
    syncStatusAreaVisibility();
  }

  function syncGenerateButton() {
    const btn = $("generateBtn");
    const txt = $("generateBtnText");
    const running = state.job && state.job.status === "running";
    const analyzing = state.analysisJob && state.analysisJob.status === "running";
    const ready = state.models && state.models.ready;

    const hostPlat = getHostPlatformTag();
    if (running) {
      btn.disabled = true;
      txt.textContent = hostPlat === "win" ? "Generating (_win on CUDA)..." : "Generating (_mac on MLX)...";
    } else if (analyzing) {
      btn.disabled = true;
      txt.textContent = "GPU Busy (Analyzing Audio)...";
    } else if (!ready) {
      btn.disabled = true;
      txt.textContent = "Download YuE2-3B Weights First";
    } else {
      btn.disabled = false;
      txt.textContent = `Generate Song (_${hostPlat})`;
    }
  }

  async function submitGenerate(e) {
    if (e) e.preventDefault();
    if ($("generateBtn").disabled) return;

    const payload = {
      title: $("songTitle").value.trim() || "Untitled Track",
      style: $("styleInput").value.trim(),
      lyrics: $("lyricsInput").value,
      cot: $("cotSelect").value,
      precision: $("precisionSelect").value,
      ode_steps: Number($("stepsSelect").value),
      max_tokens: Number($("lengthSelect").value),
      instrumental: $("instrumentalToggle").checked,
      seed: $("seedInput").value.trim() ? Number($("seedInput").value.trim()) : null,
      temperature: Number($("tempInput").value),
      top_p: Number($("topPInput").value),
      repetition_penalty: Number($("repInput").value),
      abc: $("abcInput").value.trim() || null,
      album_id: ($("targetAlbumSelect") && $("targetAlbumSelect").value) || null,
      track_stem: ($("targetStemInput") && $("targetStemInput").value.trim()) || null,
    };

    if (!payload.style) {
      toast("Please enter a genre/style prompt.", "error");
      return;
    }
    if (!payload.instrumental && !payload.lyrics.trim()) {
      toast("Please enter lyrics or enable Instrumental mode.", "error");
      return;
    }

    try {
      const job = await api("/api/generate", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      renderJob(job);
      window.scrollTo({ top: 0, behavior: "smooth" });
      toast(`Started generating "${payload.title}"`, "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // --- Album Library ---
  function toQueueItemFromAlbumTrack(track, explicitVerKey = null) {
    const ver = resolveTrackVersion(track, explicitVerKey);
    const vkey = ver.key || "default";
    const hasPlatTag = vkey === "mac" || vkey === "win" || vkey === "linux";
    const platBadge = hasPlatTag ? `${platformIcon(vkey)} ${platformLabel(vkey)}` : null;
    const streamFlacUrl = ver.flac_url || (vkey === track.active_version ? track.flac_url : null);
    const metaBits = [platBadge, track.album_title, track.artist];
    if (track.bpm) metaBits.push(track.bpm);
    if (track.key) metaBits.push(track.key);
    if (streamFlacUrl) metaBits.push("FLAC 24-bit");
    const isRelease = track.collection === "releases";
    const numPrefix = isRelease && track.track_num != null ? `#${String(track.track_num).padStart(2, "0")} ` : "";
    const baseTitle = isRelease ? track.distrokid_title || track.title : track.title;
    const dlExt = streamFlacUrl ? "flac" : (ver.format || "mp3").toLowerCase();
    const albumStemName = String(ver.track_id || "track").replace(/\.[^.]+$/, "");
    return {
      id: `${isRelease ? "release" : "album"}:${track.album_id}/${ver.track_id}`,
      groupKey: trackGroupKey(track),
      versionKey: vkey,
      versions: track.versions || {},
      rawTrack: track,
      title: `${numPrefix}${hasPlatTag ? `${baseTitle} [${platformLabel(vkey)}]` : baseTitle}`,
      baseSubtitle: metaBits.filter(Boolean).join(" · "),
      audio_url: streamFlacUrl || ver.audio_url,
      download_name: isRelease ? `${releaseFileBase(track)}.${dlExt}` : `${track.album_id}-${albumStemName}.${dlExt}`,
      album_title: track.album_title,
      artist: track.artist,
      album_id: track.album_id,
    };
  }

  function syncPlatformPrefButtons() {
    document.querySelectorAll("#platformPrefGroup .ver-seg-btn, #releasePlatformPrefGroup .ver-seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.plat === state.preferredPlatform);
    });
  }

  async function refreshAlbums() {
    try {
      const data = await api("/api/albums");
      const albums = (data.albums || []).slice();
      // Audio tracks newest-on-top; draft (.txt) tracks in natural tracklist order (#01..#NN)
      albums.forEach((album) => {
        album.tracks = (album.tracks || []).slice().sort((a, b) => {
          const aAudio = a.has_audio !== false ? 0 : 1;
          const bAudio = b.has_audio !== false ? 0 : 1;
          if (aAudio !== bAudio) return aAudio - bAudio;
          if (aAudio === 0) return (b.generated_ts || 0) - (a.generated_ts || 0);
          const aNum = a.track_num != null ? a.track_num : 9999;
          const bNum = b.track_num != null ? b.track_num : 9999;
          if (aNum !== bNum) return aNum - bNum;
          return String(a.track_id || "").localeCompare(String(b.track_id || ""));
        });
      });
      albums.sort((a, b) => (b.generated_ts || 0) - (a.generated_ts || 0));
      state.albums = albums;
      if ($("tabAlbumsCount")) {
        $("tabAlbumsCount").textContent = String(state.albums.length);
      }
      if (state.selectedAlbumId !== "all" && !state.albums.some((a) => a.id === state.selectedAlbumId)) {
        state.selectedAlbumId = "all";
      }
      syncTargetAlbumOptions();
      syncPlatformPrefButtons();
      renderAlbumTabs();
      renderAlbumList();
      syncBatchButtons();
    } catch (err) {
      console.error(err);
    }
  }

  // =====================================================================
  // --- Release View, DistroKid Upload Kit & Album Loop ---
  // =====================================================================
  const DK_FIELDS_KEY = "yue2_dk_fields";

  function loadDkFields() {
    try {
      return JSON.parse(localStorage.getItem(DK_FIELDS_KEY) || "{}") || {};
    } catch (_) {
      return {};
    }
  }

  function saveDkField(name, value) {
    const cur = loadDkFields();
    cur[name] = value;
    localStorage.setItem(DK_FIELDS_KEY, JSON.stringify(cur));
  }

  function sanitizeFileName(s) {
    return String(s || "")
      .replace(/[\\/:*?"<>|\r\n]+/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 150);
  }

  function releaseFileBase(track) {
    const num = track.track_num != null ? String(track.track_num).padStart(2, "0") : "00";
    const cleanTitle = track.distrokid_main_title || track.distrokid_title || track.title;
    return sanitizeFileName(`${num} - ${track.artist || "Artist"} - ${cleanTitle}`);
  }

  function releaseDownloadUrl(track, ver, preferFlac = false) {
    if (preferFlac && track && track.flac_url) {
      return `${track.flac_url}?download_name=${encodeURIComponent(releaseFileBase(track))}`;
    }
    const v = ver || resolveTrackVersion(track);
    if (!v || !v.audio_url) return "#";
    return `${v.audio_url}?download_name=${encodeURIComponent(releaseFileBase(track))}`;
  }

  async function copyText(text, label = "text") {
    const value = String(text ?? "");
    if (!value.trim()) {
      toast(`Nothing to copy for ${label}`, "error");
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = value;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
      } catch (__) {}
      ta.remove();
    }
    toast(`Copied ${label}`, "ok");
  }

  function downloadBlob(filename, content, mime = "text/plain;charset=utf-8") {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  function mkEl(tag, cls = "", text = null) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== null && text !== undefined) node.textContent = String(text);
    return node;
  }

  function mkBtn(cls, text, title, onClick) {
    const b = mkEl("button", cls, text);
    b.type = "button";
    if (title) b.title = title;
    b.addEventListener("click", (ev) => {
      ev.stopPropagation();
      onClick(ev);
    });
    return b;
  }

  function getSelectedRelease() {
    if (!state.releases.length) return null;
    return state.releases.find((r) => r.id === state.selectedReleaseId) || state.releases[0];
  }

  function trackSeconds(track) {
    const v = resolveTrackVersion(track);
    return Number((v && v.audio_seconds) || track.audio_seconds || 0);
  }

  function releaseTotalSeconds(release) {
    return (release.tracks || []).reduce((s, t) => s + (t.has_audio !== false ? trackSeconds(t) : 0), 0);
  }

  function fmtLongDuration(sec) {
    const total = Math.round(sec || 0);
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
  }

  function getReleaseArtist(release) {
    if (!release) return null;
    if (release.artist_profile) return release.artist_profile;
    const bySlug = release.artist_slug && state.artists[release.artist_slug];
    if (bySlug) return bySlug;
    return Object.values(state.artists || {}).find((a) => (a.name || "").toLowerCase() === (release.artist || "").toLowerCase()) || null;
  }

  function getFilteredReleaseTracks(release) {
    const q = ($("searchRelease") ? $("searchRelease").value : "").trim().toLowerCase();
    const tier = state.selectedReleaseTier || "all";
    const lang = state.selectedReleaseLang || "all";
    return (release.tracks || []).filter((t) => {
      if (tier === "perfect" && !(t.review_state === "perfect" || t.review_state === "ready_for_release")) return false;
      if (tier === "good" && t.review_state !== "good") return false;
      if (tier === "has_notes" && !t.review_notes) return false;
      if (lang !== "all" && (t.language || "") !== lang) return false;
      if (!q) return true;
      return [t.title, t.distrokid_title, t.language, t.bpm, t.key, t.genre, t.style, t.source_set, t.review_notes]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q));
    });
  }

  function populateReleaseLangFilter() {
    const sel = $("filterReleaseLang");
    if (!sel) return;
    const rel = getSelectedRelease();
    const langs = rel ? Array.from(new Set((rel.tracks || []).map((t) => t.language).filter(Boolean))).sort() : [];
    const cur = state.selectedReleaseLang;
    sel.innerHTML = "";
    const allOpt = mkEl("option", "", "All Languages");
    allOpt.value = "all";
    sel.appendChild(allOpt);
    langs.forEach((l) => {
      const o = mkEl("option", "", l);
      o.value = l;
      sel.appendChild(o);
    });
    sel.value = langs.includes(cur) ? cur : "all";
    state.selectedReleaseLang = sel.value;
  }

  async function refreshReleases() {
    try {
      const data = await api("/api/releases");
      state.releases = (data.releases || []).map((r) => {
        r.tracks = (r.tracks || []).slice().sort((a, b) => (a.track_num ?? 9999) - (b.track_num ?? 9999));
        return r;
      });
      state.artists = data.artists || {};
      if (!state.selectedReleaseId || !state.releases.some((r) => r.id === state.selectedReleaseId)) {
        state.selectedReleaseId = state.releases.length ? state.releases[0].id : null;
      }
      if ($("tabReleaseCount")) {
        $("tabReleaseCount").textContent = String(state.releases.reduce((s, r) => s + (r.track_count || 0), 0));
      }
      syncTargetAlbumOptions();
      syncPlatformPrefButtons();
      populateReleaseLangFilter();
      renderReleaseView();
    } catch (err) {
      console.error(err);
    }
  }

  function isTrackInRelease(release) {
    return Boolean(
      state.currentTrack &&
        state.currentTrack.rawTrack &&
        state.currentTrack.rawTrack.collection === "releases" &&
        state.currentTrack.rawTrack.album_id === release.id
    );
  }

  function playReleaseQueue(release, tracks, startIdx = 0, loopAlbum = null) {
    const playable = tracks.filter((t) => t.has_audio !== false);
    if (!playable.length) {
      toast("No playable tracks in this selection", "error");
      return;
    }
    if (loopAlbum !== null) setLoopMode(loopAlbum ? "album" : state.loopMode === "album" ? "off" : state.loopMode);
    const queue = playable.map((t) => toQueueItemFromAlbumTrack(t));
    playFromQueue(queue, Math.max(0, Math.min(startIdx, queue.length - 1)));
  }

  function buildDistroKidSheetText(release) {
    const f = loadDkFields();
    const artist = getReleaseArtist(release) || {};
    const tracks = release.tracks || [];
    const lines = [];
    lines.push(`DISTROKID UPLOAD SHEET — ${release.artist} — ${release.title}`);
    lines.push("=".repeat(64));
    lines.push(`Artist / Band Name     : ${release.artist}`);
    lines.push(`Album Title            : ${release.title}`);
    lines.push(`Release Type           : Album (${tracks.length} songs)`);
    lines.push(`Total Length           : ${fmtLongDuration(releaseTotalSeconds(release))}`);
    lines.push(`Primary Genre          : ${release.primary_genre || artist.primary_genre || "Electronic"}`);
    lines.push(`Secondary Genre        : ${release.secondary_genre || artist.secondary_genre || "Pop"}`);
    lines.push(`Styles                 : ${(release.styles || []).join(", ")}`);
    lines.push(`Lyrics Languages       : ${release.languages || ""}`);
    lines.push(`Songwriter (legal name): ${f.songwriter || "<fill in your legal name>"}`);
    lines.push(`Record Label           : ${f.label || release.artist}`);
    lines.push(`Release Date           : ${f.releaseDate || "<choose date>"}`);
    lines.push(`Explicit               : No (clean) — verify per track`);
    lines.push(`Cover Songs            : No — all originals`);
    lines.push(`AI Disclosure          : Vocals & music generated with AI (YuE2) — answer DistroKid's AI questions accordingly`);
    lines.push("");
    lines.push("ALBUM DESCRIPTION");
    lines.push(release.concept || "");
    if (artist.bio_en) {
      lines.push("");
      lines.push("ARTIST BIO (EN)");
      lines.push(artist.bio_en);
    }
    lines.push("");
    lines.push("TRACKLIST");
    lines.push("-".repeat(64));
    tracks.forEach((t) => {
      const ver = resolveTrackVersion(t);
      const ext = t.flac_url ? "flac" : ((ver && ver.format) || "mp3").toLowerCase();
      const storeT = t.distrokid_main_title || t.distrokid_title || t.title;
      lines.push(
        `${String(t.track_num).padStart(2, "0")}. ${storeT}  [${fmtTime(trackSeconds(t))}]  ${t.language || ""}  · ${
          t.review_state_label || ""
        }`
      );
      lines.push(`    File: ${releaseFileBase(t)}.${ext}`);
    });
    lines.push("");
    lines.push("LYRICS (plain, DistroKid format)");
    lines.push("=".repeat(64));
    tracks.forEach((t) => {
      const storeT = t.distrokid_main_title || t.distrokid_title || t.title;
      lines.push("");
      lines.push(`--- ${String(t.track_num).padStart(2, "0")}. ${storeT} ---`);
      lines.push(t.distrokid_lyrics || "(instrumental / no lyrics)");
    });
    lines.push("");
    return lines.join("\n");
  }

  function buildTracklistCsv(release) {
    const esc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const header = ["track_num", "store_title", "full_title", "duration", "seconds", "language", "genre", "bpm", "key", "mark", "explicit", "audio_file", "platforms", "source_set"];
    const rows = (release.tracks || []).map((t) => {
      const ver = resolveTrackVersion(t);
      const ext = t.flac_url ? "flac" : ((ver && ver.format) || "mp3").toLowerCase();
      return [
        t.track_num,
        t.distrokid_main_title || t.distrokid_title || t.title,
        t.distrokid_title || t.title,
        fmtTime(trackSeconds(t)),
        Math.round(trackSeconds(t)),
        t.language,
        t.genre,
        t.bpm,
        t.key,
        t.review_state,
        "No",
        `${releaseFileBase(t)}.${ext}`,
        (t.available_platforms || []).join("+"),
        t.source_set || "",
      ]
        .map(esc)
        .join(",");
    });
    return "\ufeff" + [header.join(","), ...rows].join("\r\n");
  }

  async function downloadAllReleaseAudio(release, tracks) {
    const playable = tracks.filter((t) => t.has_audio !== false);
    if (!playable.length) return;
    if (!confirm(`Download ${playable.length} audio file(s) renamed for DistroKid? Your browser may ask to allow multiple downloads.`)) return;
    for (const t of playable) {
      const a = document.createElement("a");
      a.href = releaseDownloadUrl(t, null, Boolean(t.flac_url));
      a.download = releaseFileBase(t);
      document.body.appendChild(a);
      a.click();
      a.remove();
      await new Promise((r) => setTimeout(r, 700));
    }
    toast(`Started ${playable.length} downloads`, "ok");
  }

  function renderDkField(label, value, hint = "", copyLabel = null) {
    const card = mkEl("div", "dk-field-card");
    const top = mkEl("div", "dk-field-top");
    top.appendChild(mkEl("span", "dk-field-label", label));
    if (value !== null && value !== undefined && String(value).trim()) {
      top.appendChild(mkBtn("dk-copy-mini", "Copy", `Copy ${label}`, () => copyText(value, copyLabel || label)));
    }
    card.appendChild(top);
    card.appendChild(mkEl("div", "dk-field-value", value || "—"));
    if (hint) card.appendChild(mkEl("div", "dk-field-hint", hint));
    return card;
  }

  function renderDkInputField(label, fieldName, placeholder, hint, type = "text") {
    const card = mkEl("div", "dk-field-card");
    const top = mkEl("div", "dk-field-top");
    top.appendChild(mkEl("span", "dk-field-label", label));
    const input = document.createElement("input");
    input.type = type;
    input.placeholder = placeholder;
    input.value = loadDkFields()[fieldName] || "";
    input.addEventListener("click", (ev) => ev.stopPropagation());
    input.addEventListener("input", () => saveDkField(fieldName, input.value.trim()));
    top.appendChild(mkBtn("dk-copy-mini", "Copy", `Copy ${label}`, () => copyText(input.value, label)));
    card.append(top, input);
    if (hint) card.appendChild(mkEl("div", "dk-field-hint", hint));
    return card;
  }

  function renderReleaseHero(release, visibleTracks) {
    const artist = getReleaseArtist(release) || {};
    const hero = mkEl("div", "release-hero-card");

    // Artwork column
    const artCol = mkEl("div", "release-artwork-col");
    const frame = mkEl("div", "release-artwork-frame");
    const primaryIconUrl = release.icon_preview_url || artist.icon_preview_url;
    const artUrl = state.releaseArtMode === "profile" ? artist.profile_preview_url || primaryIconUrl : primaryIconUrl || artist.profile_preview_url;
    if (artUrl) {
      const img = document.createElement("img");
      img.src = artUrl;
      img.alt = release.icon_preview_url && state.releaseArtMode !== "profile" ? `${release.title} album icon` : `${release.artist} artwork`;
      img.loading = "lazy";
      frame.appendChild(img);
    } else {
      frame.appendChild(mkEl("div", "release-artwork-fallback", "♫"));
    }
    artCol.appendChild(frame);
    const artSwitch = mkEl("div", "release-artwork-switch version-segmented");
    [["icon", release.icon_preview_url ? "Album Icon" : "Icon"], ["profile", "Portrait"]].forEach(([mode, lbl]) => {
      const b = mkBtn("ver-seg-btn" + (state.releaseArtMode === mode ? " active" : ""), lbl, `Show ${lbl.toLowerCase()} image`, () => {
        state.releaseArtMode = mode;
        renderReleaseView();
      });
      artSwitch.appendChild(b);
    });
    artCol.appendChild(artSwitch);

    // Body
    const body = mkEl("div", "release-hero-body");
    const top = mkEl("div");
    const rc = release.review_counts || {};
    const eyebrow = mkEl("div", "release-eyebrow");
    eyebrow.appendChild(mkEl("span", "", "Album"));
    eyebrow.appendChild(mkEl("span", "badge badge-accent mono", `${release.track_count} tracks · ${fmtLongDuration(releaseTotalSeconds(release))}`));
    if (rc.perfect) eyebrow.appendChild(mkEl("span", "badge badge-state-perfect", `★ ${rc.perfect} Perfect`));
    if (rc.good) eyebrow.appendChild(mkEl("span", "badge badge-state-good", `✓ ${rc.good} Good`));
    eyebrow.appendChild(
      createReleaseStateSelectEl(release.review_state, `Set release state for "${release.title}"`, (val) =>
        saveReleaseReview(release.id, { state: val })
      )
    );
    top.appendChild(eyebrow);
    top.appendChild(mkEl("h2", "release-hero-title", release.title));
    top.appendChild(mkEl("div", "release-hero-artist", release.artist));
    const genreLine = [release.primary_genre, release.secondary_genre].filter(Boolean).join(" / ");
    const subBits = [genreLine, (release.styles || []).join(" · "), release.languages].filter(Boolean);
    if (subBits.length) top.appendChild(mkEl("div", "album-sub muted", subBits.join("  ·  ")));
    if (release.concept) top.appendChild(mkEl("p", "release-hero-concept", release.concept));
    body.appendChild(top);

    // Play bar
    const bar = mkEl("div", "release-play-bar");
    const inRelease = isTrackInRelease(release);
    const isPlaying = inRelease && !audioEl.paused;
    const playBtn = mkBtn("btn-primary btn-compact", isPlaying ? "❚❚ Pause" : inRelease ? "▶ Resume" : "▶ Play Album", "Play the release from #01 in order", () => {
      if (inRelease) togglePlayPause();
      else playReleaseQueue(release, visibleTracks, 0, null);
    });
    const loopActive = state.loopMode === "album" && inRelease;
    const loopBtn = mkBtn(
      "btn-loop-album" + (loopActive ? " active" : ""),
      loopActive ? "🔁 Looping Album" : "🔁 Loop Album",
      loopActive ? "Album loop is ON — click to turn loop off" : "Play the whole album continuously in a loop (restarts at #01 after the last track)",
      () => {
        if (loopActive) {
          setLoopMode("off");
          renderReleaseView();
          toast("Album loop off", "info");
        } else if (inRelease) {
          setLoopMode("album");
          renderReleaseView();
          toast("Album loop on — playback will restart from the first track", "ok");
        } else {
          playReleaseQueue(release, visibleTracks, 0, true);
          toast("Looping album continuously", "ok");
        }
      }
    );
    const perfectTracks = (release.tracks || []).filter((t) => t.review_state === "perfect" || t.review_state === "ready_for_release");
    const perfectBtn = mkBtn("btn-secondary btn-compact", `★ Play Perfect (${perfectTracks.length})`, "Play only the Perfect-marked tracks", () =>
      playReleaseQueue(release, perfectTracks, 0, null)
    );
    const shuffleBtn = mkBtn("btn-secondary btn-compact", "⇄ Shuffle", "Play visible tracks in random order", () => {
      const shuffled = visibleTracks.slice();
      for (let i = shuffled.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
      }
      playReleaseQueue(release, shuffled, 0, null);
    });
    bar.append(playBtn, loopBtn, perfectBtn, shuffleBtn);
    body.appendChild(bar);

    hero.append(artCol, body);
    return hero;
  }

  function renderDistroKidSheet(release, visibleTracks) {
    const artist = getReleaseArtist(release) || {};
    const sheet = mkEl("div", "dk-sheet" + (state.dkSheetCollapsed ? " collapsed" : ""));
    const header = mkEl("div", "dk-sheet-header");
    const title = mkEl("div", "dk-sheet-title", `${state.dkSheetCollapsed ? "▸" : "▾"} 📦 DistroKid Upload Info`);
    header.appendChild(title);
    const actions = mkEl("div", "dk-art-row");
    actions.append(
      mkBtn("btn-secondary btn-compact", "📋 Copy Full Sheet", "Copy all album fields, tracklist & lyrics as text", () =>
        copyText(buildDistroKidSheetText(release), "DistroKid upload sheet")
      ),
      mkBtn("btn-secondary btn-compact", "⬇ Sheet .txt", "Download the full upload sheet as a text file", () =>
        downloadBlob(sanitizeFileName(`${release.artist} - ${release.title} - DistroKid Sheet`) + ".txt", buildDistroKidSheetText(release))
      ),
      mkBtn("btn-secondary btn-compact", "⬇ Tracklist .csv", "Download tracklist spreadsheet", () =>
        downloadBlob(sanitizeFileName(`${release.artist} - ${release.title} - Tracklist`) + ".csv", buildTracklistCsv(release), "text/csv;charset=utf-8")
      ),
      mkBtn("btn-move btn-move-examples", `⬇ All Audio (${visibleTracks.filter((t) => t.has_audio !== false).length})`, "Download every visible track renamed as '## - Artist - Title'", () =>
        downloadAllReleaseAudio(release, visibleTracks)
      )
    );
    header.appendChild(actions);
    header.addEventListener("click", () => {
      state.dkSheetCollapsed = !state.dkSheetCollapsed;
      renderReleaseView();
    });
    sheet.appendChild(header);

    const body = mkEl("div", "dk-sheet-body");
    const formats = Array.from(new Set((release.tracks || []).map((t) => (resolveTrackVersion(t) || {}).format).filter(Boolean)));
    body.appendChild(
      mkEl(
        "div",
        "dk-tip-banner",
        `Copy each field into DistroKid's upload form in order. Tracks are pre-sequenced (#01–#${String(release.review_counts?.perfect || 0).padStart(2, "0")} ★ Perfect first, then ✓ Good). ` +
          `Audio files are ${formats.join("/") || "MP3"} — DistroKid accepts MP3, but WAV/FLAC is preferred if you have lossless masters. ` +
          `Songwriter must be a real legal name, and artwork must be 3000×3000 with no URLs/social handles. Review DistroKid's current AI-content questions before submitting.`
      )
    );

    // Your inputs
    const inputsGrid = mkEl("div", "dk-fields-grid");
    inputsGrid.append(
      renderDkInputField("Songwriter (legal name) *", "songwriter", "e.g. First Last", "Required by DistroKid for every track — real name, not the artist name"),
      renderDkInputField("Record Label (optional)", "label", release.artist, "Leave blank to default to the artist name"),
      renderDkInputField("Release Date", "releaseDate", "", "Pick ≥ 2–3 weeks ahead for playlist pitching", "date")
    );
    body.appendChild(inputsGrid);

    const titleLang =
      release.title_language || (/[\u0400-\u04ff]/.test(release.title || "") ? "Ukrainian" : "English");
    const subGenre = release.electronic_subgenre || "Indie Dance / Nu Disco";

    // Album fields
    const grid = mkEl("div", "dk-fields-grid");
    grid.append(
      renderDkField("Artist / Band Name", release.artist, "Use exactly the same spelling on both releases"),
      renderDkField("Album Title", release.title),
      renderDkField("Release Type", `Album · ${release.track_count} songs`),
      renderDkField("Total Length", fmtLongDuration(releaseTotalSeconds(release))),
      renderDkField("Primary Genre", release.primary_genre || artist.primary_genre || "Electronic"),
      renderDkField("Electronic Subgenre", subGenre, "DistroKid Electronic subgenre dropdown"),
      renderDkField("Secondary Genre", release.secondary_genre || artist.secondary_genre || "Pop"),
      renderDkField("Album Title Language", titleLang, "Select this in DistroKid's Language dropdown"),
      renderDkField("Lyrics Languages", release.languages),
      renderDkField("Explicit Lyrics", "No (Clean)", "All tracks are clean"),
      renderDkField("AI-Generated Audio/Lyrics", "Yes (YuE2 · Apache-2.0)", "Check Audio/Music (and Lyrics where applicable)"),
      renderDkField("FLAC Folder on Disk", `albums/flac/release/${release.id}`, "Unified Google Drive-synced 24-bit / 48 kHz lossless FLAC masters")
    );
    body.appendChild(grid);

    // Description & bios
    const bioGrid = mkEl("div", "dk-bio-grid");
    const mkBio = (lbl, text) => {
      const box = mkEl("div", "dk-bio-box");
      const top = mkEl("div", "dk-field-top");
      top.appendChild(mkEl("span", "dk-field-label", lbl));
      if (text) top.appendChild(mkBtn("dk-copy-mini", "Copy", `Copy ${lbl}`, () => copyText(text, lbl)));
      box.append(top, mkEl("p", "dk-bio-text", text || "—"));
      return box;
    };
    bioGrid.append(mkBio("Album Description", release.concept), mkBio("Artist Bio (EN)", artist.bio_en), mkBio("Artist Bio (UA)", artist.bio_ua));
    body.appendChild(bioGrid);

    // Artwork downloads
    const hasAlbumIcon = Boolean(release.icon_images && Object.keys(release.icon_images).length);
    const artBox = mkEl("div", "dk-bio-box");
    artBox.appendChild(
      mkEl(
        "span",
        "dk-field-label",
        hasAlbumIcon
          ? "Artwork Files (dedicated album icon + artist assets — 1:1 RGB PNG, no text)"
          : "Artwork Files (artist assets — 1:1, no text)"
      )
    );
    const artRow = mkEl("div", "dk-art-row");
    const addArt = (map, kind) => {
      Object.entries(map || {})
        .sort((a, b) => parseInt(b[0], 10) - parseInt(a[0], 10))
        .forEach(([res, info]) => {
          const a = mkEl("a", "btn-dk-chip", `⬇ ${kind} ${res} (${info.size_mb} MB)`);
          a.href = `${info.url}?download=1`;
          a.download = info.filename;
          a.title = res === "3000x3000" ? "Recommended for DistroKid cover art" : info.filename;
          artRow.appendChild(a);
        });
    };
    if (hasAlbumIcon) addArt(release.icon_images, "Album Icon");
    addArt(artist.icon_images, hasAlbumIcon ? "Artist Icon" : "Icon");
    addArt(artist.profile_images, "Portrait");
    if (!artRow.children.length) artRow.appendChild(mkEl("span", "muted", "No artwork found in release folder or albums/artists/"));
    artBox.appendChild(artRow);
    artBox.appendChild(
      mkEl(
        "div",
        "dk-field-hint",
        hasAlbumIcon
          ? "Dedicated 24-bit RGB album cover ready for DistroKid (3000×3000 master, or 2400×2400 < 10 MB)."
          : "Album cover: use a 3000×3000 image (DistroKid minimum). These are artist assets — a dedicated album cover is recommended if you have one."
      )
    );
    body.appendChild(artBox);

    sheet.appendChild(body);
    return sheet;
  }

  function renderReleaseTrackCard(release, track, queueTracks) {
    const hasAudio = track.has_audio !== false;
    const activeVer = hasAudio ? resolveTrackVersion(track) : null;
    const gkey = trackGroupKey(track);
    const isCurrent = Boolean(state.currentTrack && state.currentTrack.groupKey === gkey);
    const isPlaying = isCurrent && !audioEl.paused;
    const stMeta = getReviewStateMeta(track.review_state);
    const reviewKey = track.review_key || track.txt_stem || track.track_id;

    const card = mkEl("div", "song-card" + (isCurrent ? " playing" : "") + (stMeta.cardCls ? ` ${stMeta.cardCls}` : ""));
    card.appendChild(mkEl("span", "release-track-num mono", track.track_num != null ? String(track.track_num).padStart(2, "0") : "—"));

    const playBtn = mkBtn("play-circle", isPlaying ? "❚❚" : "▶", isPlaying ? "Pause" : "Play from this track", () => {
      if (isCurrent) {
        togglePlayPause();
        return;
      }
      const playable = queueTracks.filter((t) => t.has_audio !== false);
      const idx = playable.findIndex((t) => trackGroupKey(t) === gkey);
      playReleaseQueue(release, playable, Math.max(0, idx), null);
    });
    if (!hasAudio) playBtn.disabled = true;
    card.appendChild(playBtn);

    const info = mkEl("div", "song-info");
    const titleLine = mkEl("div", "song-title-line");
    titleLine.appendChild(mkEl("span", "song-title", track.distrokid_title || track.title));
    if (track.source_set) {
      const src = mkEl("span", "track-timestamp mono", `from ${track.source_set.replace(/^opposites-/, "")} #${String(track.source_track_num || "").padStart(2, "0")}`);
      src.title = `Originally ${track.source_set}`;
      titleLine.appendChild(src);
    }
    info.appendChild(titleLine);
    info.appendChild(mkEl("div", "song-style", track.genre || track.style || ""));

    const badges = mkEl("div", "badges-row");
    if (hasAudio) badges.appendChild(mkEl("span", "badge badge-accent mono", fmtTime(activeVer.audio_seconds)));
    if (hasAudio && activeVer.truncated) badges.appendChild(mkEl("span", "badge badge-truncated", "⚠ Truncated"));
    if (track.language) badges.appendChild(mkEl("span", "badge", track.language));
    if (track.bpm) badges.appendChild(mkEl("span", "badge mono", track.bpm));
    if (track.key) badges.appendChild(mkEl("span", "badge mono", track.key));
    (track.available_platforms || []).forEach((p) => {
      const ver = (track.versions || {})[p];
      if (!ver) return;
      const isVerActive = activeVer && activeVer.key === p;
      const isVerPlaying = isCurrent && state.currentTrack.versionKey === p && !audioEl.paused;
      const b = mkBtn(
        `ver-pill ver-${p}` + (isVerActive ? " active" : "") + (isVerPlaying ? " playing" : ""),
        `${isVerPlaying ? "❚❚" : "▶"} ${platformIcon(p)} ${platformLabel(p)} · ${fmtTime(ver.audio_seconds)}`,
        `Listen to ${platformLabel(p)} version (${ver.track_id})`,
        () => {
          state.selectedTrackVersion[gkey] = p;
          const playable = queueTracks.filter((t) => t.has_audio !== false);
          const queue = playable.map((t) =>
            trackGroupKey(t) === gkey ? toQueueItemFromAlbumTrack(t, p) : toQueueItemFromAlbumTrack(t)
          );
          const idx = Math.max(0, playable.findIndex((t) => trackGroupKey(t) === gkey));
          const targetId = queue[idx] && queue[idx].id;
          if (state.currentTrack && state.currentTrack.id === targetId) {
            togglePlayPause();
            return;
          }
          playFromQueue(queue, idx);
        }
      );
      badges.appendChild(b);
    });
    info.appendChild(badges);

    if (track.review_notes) info.appendChild(mkEl("div", "review-note-banner", `📝 ${track.review_notes}`));

    // Per-track DistroKid strip
    const storeTitle = track.distrokid_main_title || track.distrokid_title || track.title;
    const fullTitle = track.distrokid_title || track.title;
    const dk = mkEl("div", "dk-track-bar");
    dk.appendChild(mkEl("span", "dk-track-label", "DistroKid"));
    dk.appendChild(
      mkBtn("btn-dk-chip", `📋 Title: ${storeTitle}`, `Copy store-clean title "${storeTitle}"`, () =>
        copyText(storeTitle, `store title #${track.track_num}`)
      )
    );
    if (fullTitle && fullTitle !== storeTitle) {
      dk.appendChild(
        mkBtn("btn-dk-chip", "📋 Bilingual Title", `Copy full title "${fullTitle}"`, () =>
          copyText(fullTitle, `full title #${track.track_num}`)
        )
      );
    }
    dk.appendChild(
      mkBtn("btn-dk-chip", "📋 Lyrics", "Copy plain lyrics (section tags removed for DistroKid)", () =>
        copyText(track.distrokid_lyrics || "", `lyrics #${track.track_num}`)
      )
    );
    if (track.flac_url) {
      const flacDl = mkEl(
        "a",
        "btn-dk-chip dk-audio-dl",
        `⬇ FLAC 24-bit/48kHz (${track.flac_size_mb} MB)`
      );
      flacDl.href = releaseDownloadUrl(track, activeVer, true);
      flacDl.download = `${releaseFileBase(track)}.flac`;
      flacDl.title = `Download lossless 24-bit / 48 kHz FLAC master (${releaseFileBase(track)}.flac)`;
      flacDl.addEventListener("click", (ev) => ev.stopPropagation());
      dk.appendChild(flacDl);
    }
    if (hasAudio) {
      const dl = mkEl("a", "btn-dk-chip", `⬇ MP3`);
      dl.href = releaseDownloadUrl(track, activeVer, false);
      dl.download = releaseFileBase(track);
      dl.title = `Download MP3 copy (${releaseFileBase(track)}.mp3)`;
      dl.addEventListener("click", (ev) => ev.stopPropagation());
      dk.appendChild(dl);
    }
    info.appendChild(dk);

    const actions = mkEl("div", "song-actions");
    actions.appendChild(
      createStateSelectEl(track.review_state || "", `Set mark for "${track.title}"`, (val) =>
        saveTrackReview(track.album_id, reviewKey, { state: val }, track.title, "releases")
      )
    );
    actions.appendChild(mkBtn("btn-icon", "☰", "Inspect lyrics, versions, concept & style prompt", () => openAlbumTrackModal(track, activeVer ? activeVer.key : null)));

    card.append(info, actions);
    return card;
  }

  function renderReleaseView() {
    const content = $("releaseContent");
    if (!content) return;
    const tabsEl = $("releaseSelectorTabs");
    const summary = $("releaseSummaryBadge");

    if (!state.releases.length) {
      if (summary) summary.textContent = "0";
      if (tabsEl) tabsEl.classList.add("hidden");
      content.innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">🚀</div>
          <div class="empty-title">No releases found</div>
          <p class="muted">Place release album folders inside <code>albums/release/</code>.</p>
        </div>`;
      return;
    }

    const release = getSelectedRelease();
    if (summary) summary.textContent = `${state.releases.length} release${state.releases.length > 1 ? "s" : ""} · ${release.track_count} tracks`;

    if (tabsEl) {
      tabsEl.innerHTML = "";
      tabsEl.classList.toggle("hidden", state.releases.length < 1);
      state.releases.forEach((r) => {
        const relStateMeta = getReleaseAlbumStateMeta(r.review_state);
        const b = mkBtn(
          `album-tab ${relStateMeta.tabCls}` + (r.id === release.id ? " active" : ""),
          "",
          `${r.artist} — ${r.title} (${relStateMeta.label})`,
          () => {
            state.selectedReleaseId = r.id;
            populateReleaseLangFilter();
            renderReleaseView();
          }
        );
        b.append(mkEl("span", "album-tab-name", `${r.artist} — ${r.title}`), mkEl("span", "album-tab-count mono", r.track_count));
        tabsEl.appendChild(b);
      });
    }

    const visible = getFilteredReleaseTracks(release);
    const scrollY = window.scrollY;
    content.innerHTML = "";
    content.appendChild(renderReleaseHero(release, visible));
    content.appendChild(renderDistroKidSheet(release, visible));

    const tiers = [
      { key: "perfect", cls: "tier-perfect", label: "★ Part I — Perfect", match: (t) => t.review_state === "perfect" || t.review_state === "ready_for_release" },
      { key: "good", cls: "tier-good", label: "✓ Part II — Good", match: (t) => t.review_state === "good" },
      { key: "other", cls: "", label: "Other / Unmarked", match: (t) => !["perfect", "ready_for_release", "good"].includes(t.review_state) },
    ];
    let anyShown = false;
    tiers.forEach((tier) => {
      const tierTracks = visible.filter(tier.match);
      if (!tierTracks.length) return;
      anyShown = true;
      const sec = mkEl("div", "release-tier-section");
      const head = mkEl("div", `release-tier-header ${tier.cls}`);
      const nums = tierTracks.map((t) => t.track_num).filter((n) => n != null);
      const range = nums.length ? ` (#${String(Math.min(...nums)).padStart(2, "0")}–#${String(Math.max(...nums)).padStart(2, "0")})` : "";
      head.appendChild(mkEl("div", "release-tier-title", `${tier.label}${range}`));
      const headRight = mkEl("div", "dk-art-row");
      const tierSecs = tierTracks.reduce((s, t) => s + trackSeconds(t), 0);
      headRight.appendChild(mkEl("span", "badge mono", `${tierTracks.length} tracks · ${fmtLongDuration(tierSecs)}`));
      headRight.appendChild(mkBtn("btn-secondary btn-compact", "▶ Play Part", `Play ${tier.label}`, () => playReleaseQueue(release, tierTracks, 0, null)));
      head.appendChild(headRight);
      sec.appendChild(head);
      tierTracks.forEach((t) => sec.appendChild(renderReleaseTrackCard(release, t, visible)));
      content.appendChild(sec);
    });
    if (!anyShown) {
      content.appendChild(mkEl("div", "empty-state", "No tracks match the current filters."));
    }
    if (Math.abs(window.scrollY - scrollY) > 2) window.scrollTo(0, scrollY);
  }

  // --- Loop Mode (Off / Album / Track) ---
  function setLoopMode(mode) {
    const next = mode === "album" || mode === "track" ? mode : "off";
    state.loopMode = next;
    localStorage.setItem("yue2_loop_mode", next);
    audioEl.loop = next === "track";
    syncPlayerQueueUI();
  }

  function cycleLoopMode() {
    const order = ["off", "album", "track"];
    const idx = order.indexOf(state.loopMode);
    setLoopMode(order[(idx + 1) % order.length]);
    const labels = { off: "Loop off", album: "Looping whole album / queue", track: "Looping current track" };
    toast(labels[state.loopMode], "info");
    if (state.activeTab === "release") renderReleaseView();
  }

  async function playGeneratedSongById(songId, albumId = null, albumTrackId = null) {
    try {
      if (albumId && albumTrackId) {
        const album = state.albums.find((a) => a.id === albumId);
        if (album) {
          for (const tr of album.tracks || []) {
            const versions = tr.versions || {};
            const matchedKey = Object.keys(versions).find((k) => versions[k].track_id === albumTrackId);
            if (matchedKey || tr.track_id === albumTrackId) {
              if (matchedKey) state.selectedTrackVersion[trackGroupKey(tr)] = matchedKey;
              renderAlbumList();
              const item = toQueueItemFromAlbumTrack(tr, matchedKey || null);
              playFromQueue([item], 0);
              return;
            }
          }
        }
      }
      const song = await api(`/api/songs/${encodeURIComponent(songId)}`);
      if (!song) return;
      const plat = song.platform || getHostPlatformTag();
      const platTag = `${platformIcon(plat)} ${platformLabel(plat)}`;
      const item = {
        id: `song:${song.id}`,
        title: `${song.title} [${platformLabel(plat)}]`,
        baseSubtitle: `${platTag} · Generated · ${song.precision} · ${song.ode_steps} steps · 48kHz FLAC`,
        audio_url: song.audio_url,
        download_name: `${song.id}.flac`,
        album_title: "YuE2 Studio",
        artist: `Generated (${platformLabel(plat)})`,
      };
      playFromQueue([item], 0);
    } catch (err) {
      console.error(err);
    }
  }

  function renderAlbumTabs() {
    const tabsEl = $("albumTabs");
    if (!tabsEl) return;
    tabsEl.innerHTML = "";
    if (!state.albums.length) {
      tabsEl.classList.add("hidden");
      return;
    }
    tabsEl.classList.remove("hidden");

    const totalTracks = state.albums.reduce((acc, a) => acc + (a.track_count || 0), 0);
    const allBtn = document.createElement("button");
    allBtn.type = "button";
    allBtn.className = "album-tab" + (state.selectedAlbumId === "all" ? " active" : "");
    allBtn.innerHTML = `<span>All Albums</span><span class="album-tab-count mono">${totalTracks}</span>`;
    allBtn.addEventListener("click", () => {
      state.selectedAlbumId = "all";
      renderAlbumTabs();
      renderAlbumList();
      syncBatchButtons();
    });
    tabsEl.appendChild(allBtn);

    state.albums.forEach((album) => {
      const isDraftOnly = (album.audio_track_count ?? album.track_count) === 0;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "album-tab" +
        (state.selectedAlbumId === album.id ? " active" : "") +
        (isDraftOnly ? " album-tab-draft" : "");
      btn.innerHTML = `<span class="album-tab-name"></span><span class="album-tab-count mono">${album.track_count}</span>`;
      btn.querySelector(".album-tab-name").textContent = album.title;
      const noteLine = album.review_notes ? `\nNote: ${album.review_notes}` : "";
      btn.title =
        (isDraftOnly
          ? `${album.title} — ${album.artist}\nDraft album (${album.track_count} prompts ready to generate)`
          : `${album.title} — ${album.artist}\nGenerated: ${fmtTimestamp(album.generated_at, true)} (${album.track_count} tracks)`) +
        noteLine;
      btn.addEventListener("click", () => {
        state.selectedAlbumId = album.id;
        state.collapsedAlbums.delete(album.id);
        renderAlbumTabs();
        renderAlbumList();
        syncBatchButtons();
      });
      tabsEl.appendChild(btn);
    });
  }

  function getFilteredAlbumGroups() {
    const q = $("searchLibrary").value.trim().toLowerCase();
    const sf = ($("filterReviewState") && $("filterReviewState").value) || state.selectedStateFilter || "all";
    const groups = [];
    state.albums.forEach((album) => {
      if (state.selectedAlbumId !== "all" && album.id !== state.selectedAlbumId) return;
      const albumMatchesQuery =
        !q ||
        (album.title || "").toLowerCase().includes(q) ||
        (album.artist || "").toLowerCase().includes(q) ||
        (album.concept || "").toLowerCase().includes(q) ||
        (album.languages || "").toLowerCase().includes(q) ||
        (album.review_notes || "").toLowerCase().includes(q) ||
        (album.review_state_label || "").toLowerCase().includes(q);

      const queryFiltered = (album.tracks || []).filter((t) => {
        if (albumMatchesQuery) return true;
        return (
          (t.title || "").toLowerCase().includes(q) ||
          (t.style || "").toLowerCase().includes(q) ||
          (t.genre || "").toLowerCase().includes(q) ||
          (t.mood || "").toLowerCase().includes(q) ||
          (t.key || "").toLowerCase().includes(q) ||
          (t.bpm || "").toLowerCase().includes(q) ||
          (t.language || "").toLowerCase().includes(q) ||
          (t.review_notes || "").toLowerCase().includes(q) ||
          (t.review_state_label || "").toLowerCase().includes(q)
        );
      });

      let tracks = queryFiltered;
      if (sf === "has_notes") {
        const withNotes = queryFiltered.filter((t) => Boolean(t.review_notes));
        tracks = withNotes.length > 0 ? withNotes : album.review_notes ? queryFiltered : [];
      } else if (sf === "unmarked") {
        tracks = queryFiltered.filter((t) => !t.review_state);
      } else if (sf !== "all") {
        const stateMatched = queryFiltered.filter((t) => t.review_state === sf);
        tracks = stateMatched.length > 0 ? stateMatched : album.review_state === sf ? queryFiltered : [];
      }

      if (tracks.length > 0) {
        groups.push({ album, tracks });
      }
    });
    return groups;
  }

  function syncCollapseAllBtn() {
    const btn = $("toggleAllAlbumsBtn");
    if (!btn) return;
    if (!state.albums.length) {
      btn.classList.add("hidden");
      return;
    }
    btn.classList.remove("hidden");
    const allCollapsed = state.albums.every((a) => state.collapsedAlbums.has(a.id));
    btn.textContent = allCollapsed ? "Expand All" : "Collapse All";
  }

  function toggleAlbumCollapse(albumId) {
    if (state.collapsedAlbums.has(albumId)) {
      state.collapsedAlbums.delete(albumId);
    } else {
      state.collapsedAlbums.add(albumId);
    }
    syncCollapseAllBtn();
    renderAlbumList();
  }

  function renderAlbumList() {
    const totalTracks = state.albums.reduce((acc, a) => acc + (a.track_count || 0), 0);
    const totalAudio = state.albums.reduce((acc, a) => acc + (a.audio_track_count ?? a.track_count ?? 0), 0);
    const totalDrafts = state.albums.reduce((acc, a) => acc + (a.draft_track_count || 0), 0);
    $("libraryCount").textContent =
      totalDrafts > 0
        ? `${state.albums.length} albums · ${totalAudio} audio · ${totalDrafts} drafts`
        : `${state.albums.length} albums · ${totalTracks} tracks`;
    syncCollapseAllBtn();

    const groups = getFilteredAlbumGroups();
    const list = $("songList");
    const activeEl = document.activeElement;
    const focusedEditorKey = activeEl && activeEl.dataset ? activeEl.dataset.editorKey || null : null;
    const focusedSelStart = focusedEditorKey && typeof activeEl.selectionStart === "number" ? activeEl.selectionStart : null;
    const focusedSelEnd = focusedEditorKey && typeof activeEl.selectionEnd === "number" ? activeEl.selectionEnd : null;

    if (!groups.length) {
      list.innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">♫</div>
          <div class="empty-title">${state.albums.length ? "No matching album tracks" : "No albums found"}</div>
          <p class="muted">${state.albums.length ? "Try a different filter or select All Albums." : "Add album folders with audio or .txt prompts into <code>albums/</code>."}</p>
        </div>`;
      return;
    }

    const visiblePlayableTracks = [];
    groups.forEach((g) =>
      g.tracks.forEach((t) => {
        if (t.has_audio !== false) visiblePlayableTracks.push(t);
      })
    );

    list.innerHTML = "";
    groups.forEach(({ album, tracks }) => {
      const isCollapsed = state.collapsedAlbums.has(album.id);
      const section = document.createElement("div");
      section.className = "album-group" + (isCollapsed ? " collapsed" : "");

      const playableAlbumTracks = tracks.filter((t) => t.has_audio !== false);
      const draftAlbumCount = tracks.length - playableAlbumTracks.length;
      const albumTrackIds = new Set();
      playableAlbumTracks.forEach((t) => {
        albumTrackIds.add(`album:${t.id}`);
        Object.values(t.versions || {}).forEach((v) => {
          albumTrackIds.add(`album:${t.album_id}/${v.track_id}`);
        });
      });
      const isAlbumActive = state.currentTrack && albumTrackIds.has(state.currentTrack.id);
      const isAlbumPlaying = isAlbumActive && !audioEl.paused;

      const header = document.createElement("div");
      header.className = "album-header-card" + (isAlbumActive ? " active" : "");
      header.setAttribute("role", "button");
      header.setAttribute("tabindex", "0");
      header.setAttribute("aria-expanded", String(!isCollapsed));
      header.addEventListener("click", () => toggleAlbumCollapse(album.id));
      header.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          toggleAlbumCollapse(album.id);
        }
      });

      const albumGenFull = fmtTimestamp(album.generated_at, true);
      const albumGenShort = fmtTimestamp(album.generated_at, false);
      const firstGenFull = fmtTimestamp(album.first_generated_at, true);
      const albumTimeTooltip =
        playableAlbumTracks.length === 0
          ? `Prompts prepared: ${albumGenFull}`
          : album.first_generated_at && album.first_generated_at !== album.generated_at
          ? `Latest track generated: ${albumGenFull}\nEarliest track generated: ${firstGenFull}`
          : `Generated: ${albumGenFull}`;

      let countBadgeText = `${tracks.length} tracks · ${fmtTime(album.total_seconds)}`;
      let countBadgeClass = "badge badge-accent mono";
      if (playableAlbumTracks.length === 0) {
        countBadgeText = `${tracks.length} prompts · Draft`;
        countBadgeClass = "badge badge-draft mono";
      } else if (draftAlbumCount > 0) {
        countBadgeText = `${playableAlbumTracks.length} audio · ${draftAlbumCount} drafts · ${fmtTime(album.total_seconds)}`;
      }
      const platCounts = [];
      if (album.mac_track_count > 0) platCounts.push(`🍎 ${album.mac_track_count}`);
      if (album.win_track_count > 0) platCounts.push(`🪟 ${album.win_track_count}`);
      const platSummaryHtml = platCounts.length
        ? `<span class="badge mono" title="Available platform renders in this album">${platCounts.join(" · ")}</span>`
        : "";

      const rc = album.review_counts || {};
      const rcBits = [];
      if (rc.ready_for_release > 0) rcBits.push(`🚀 ${rc.ready_for_release}`);
      if (rc.perfect > 0) rcBits.push(`★ ${rc.perfect}`);
      if (rc.good > 0) rcBits.push(`✓ ${rc.good}`);
      if (rc.bad > 0) rcBits.push(`✕ ${rc.bad}`);
      const reviewSummaryHtml = rcBits.length
        ? `<span class="badge mono" title="Marked songs in this album">${rcBits.join(" · ")}</span>`
        : "";

      const albumEditorKey = `album:${album.id}`;
      const isAlbumNoteOpen = state.openNoteEditors.has(albumEditorKey);

      const headerMeta = document.createElement("div");
      headerMeta.className = "album-header-meta";
      headerMeta.innerHTML = `
        <div class="album-title-row">
          <span class="album-chevron" aria-hidden="true">${isCollapsed ? "▸" : "▾"}</span>
          <span class="album-title"></span>
          <span class="${countBadgeClass}">${countBadgeText}</span>
          ${platSummaryHtml}
          ${reviewSummaryHtml}
          <span class="timestamp-pill mono" title=""></span>
        </div>
        <div class="album-sub muted"></div>
        ${album.concept ? '<div class="album-concept muted"></div>' : ""}`;
      headerMeta.querySelector(".album-title").textContent = album.title;
      const albumTsEl = headerMeta.querySelector(".timestamp-pill");
      albumTsEl.textContent = playableAlbumTracks.length === 0 ? `✦ ${albumGenShort}` : `🕒 ${albumGenShort}`;
      albumTsEl.title = albumTimeTooltip;
      const langSuffix = album.languages ? ` · ${album.languages}` : "";
      headerMeta.querySelector(".album-sub").textContent = `${album.artist} · albums/${album.id}${langSuffix}`;
      if (album.concept) {
        headerMeta.querySelector(".album-concept").textContent = album.concept;
      }
      if (album.review_notes && !isAlbumNoteOpen) {
        const albNoteEl = document.createElement("div");
        albNoteEl.className = "review-note-banner album-note-banner";
        albNoteEl.title = "Click to edit album update notes";
        albNoteEl.textContent = `📝 Album note: ${album.review_notes}`;
        albNoteEl.addEventListener("click", (ev) => {
          ev.stopPropagation();
          state.openNoteEditors.add(albumEditorKey);
          renderAlbumList();
          const ta = list.querySelector(`textarea[data-editor-key="${CSS.escape(albumEditorKey)}"]`);
          if (ta) ta.focus();
        });
        headerMeta.appendChild(albNoteEl);
      }

      const headerActions = document.createElement("div");
      headerActions.className = "album-header-actions";

      const collapseBtn = document.createElement("button");
      collapseBtn.type = "button";
      collapseBtn.className = "btn-secondary btn-compact album-collapse-btn";
      collapseBtn.textContent = isCollapsed ? `▸ Show (${tracks.length})` : "▾ Collapse";
      collapseBtn.title = isCollapsed ? "Expand album tracks" : "Collapse album tracks";
      collapseBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        toggleAlbumCollapse(album.id);
      });

      const albumMissingCount = Number(album.missing_for_host_count || 0);
      const gpuBusyNow = Boolean(
        (state.job && state.job.status === "running") ||
          (state.analysisJob && state.analysisJob.status === "running")
      );
      const modelsReadyNow = Boolean(state.models && state.models.ready);
      const hostPlatNow = getHostPlatformTag();

      const albNoteBtn = document.createElement("button");
      albNoteBtn.type = "button";
      albNoteBtn.className =
        "btn-secondary btn-compact btn-note-toggle" + (album.review_notes ? " has-note" : "");
      albNoteBtn.textContent = album.review_notes ? "📝 Note*" : "📝 Note";
      albNoteBtn.title = album.review_notes
        ? `Edit album update note:\n${album.review_notes}`
        : `Add update notes for album "${album.title}"`;
      albNoteBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (state.openNoteEditors.has(albumEditorKey)) {
          delete state.noteDrafts[albumEditorKey];
          state.openNoteEditors.delete(albumEditorKey);
          renderAlbumList();
        } else {
          state.openNoteEditors.add(albumEditorKey);
          renderAlbumList();
          const ta = list.querySelector(`textarea[data-editor-key="${CSS.escape(albumEditorKey)}"]`);
          if (ta) ta.focus();
        }
      });

      headerActions.append(albNoteBtn);

      if (album.id !== "examples") {
        const albToExamplesBtn = document.createElement("button");
        albToExamplesBtn.type = "button";
        albToExamplesBtn.className = "btn-move btn-move-examples";
        albToExamplesBtn.textContent = "→ Examples";
        albToExamplesBtn.title = `Move all tracks from "${album.title}" into examples/`;
        albToExamplesBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          moveAlbumToTarget(album, "examples");
        });
        headerActions.appendChild(albToExamplesBtn);
      }

      const albDeleteBtn = document.createElement("button");
      albDeleteBtn.type = "button";
      albDeleteBtn.className = "btn-icon btn-delete-icon";
      albDeleteBtn.textContent = "🗑";
      albDeleteBtn.title = `Remove album "${album.title}" (albums/${album.id})`;
      albDeleteBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        removeEntireAlbum(album);
      });

      headerActions.append(albDeleteBtn, collapseBtn);

      if (albumMissingCount > 0) {
        const genAlbBtn = document.createElement("button");
        genAlbBtn.type = "button";
        genAlbBtn.className = "btn-batch btn-compact";
        genAlbBtn.disabled = gpuBusyNow || !modelsReadyNow;
        genAlbBtn.textContent = `⚡ ${platformIcon(hostPlatNow)} Generate (${albumMissingCount})`;
        genAlbBtn.title = gpuBusyNow
          ? "GPU is currently busy"
          : !modelsReadyNow
          ? "Download YuE2-3B weights first"
          : `Sequentially generate all ${albumMissingCount} ungenerated _${hostPlatNow} track(s) in "${album.title}"`;
        genAlbBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          triggerBatchGenerateMissing(album.id);
        });
        headerActions.appendChild(genAlbBtn);
      }

      if (playableAlbumTracks.length > 0) {
        const playAlbumBtn = document.createElement("button");
        playAlbumBtn.type = "button";
        playAlbumBtn.className = "btn-secondary btn-compact album-play-btn";
        playAlbumBtn.textContent = isAlbumPlaying ? "❚❚ Pause" : "▶ Play Album";
        playAlbumBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (isAlbumActive) {
            togglePlayPause();
          } else {
            state.collapsedAlbums.delete(album.id);
            const queue = playableAlbumTracks.map((t) => toQueueItemFromAlbumTrack(t));
            playFromQueue(queue, 0);
          }
        });
        headerActions.appendChild(playAlbumBtn);

        const isLoopingThisAlbum = isAlbumActive && state.loopMode === "album";
        const loopAlbumBtn = document.createElement("button");
        loopAlbumBtn.type = "button";
        loopAlbumBtn.className = "btn-secondary btn-compact album-play-btn" + (isLoopingThisAlbum ? " active" : "");
        loopAlbumBtn.textContent = isLoopingThisAlbum ? "🔁 Looping" : "🔁 Loop";
        loopAlbumBtn.title = "Play all tracks in this album continuously in a loop";
        loopAlbumBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (isLoopingThisAlbum) {
            setLoopMode("off");
            renderAlbumList();
            toast("Album loop off", "info");
          } else if (isAlbumActive) {
            setLoopMode("album");
            renderAlbumList();
            toast(`Looping "${album.title}"`, "ok");
          } else {
            state.collapsedAlbums.delete(album.id);
            setLoopMode("album");
            const queue = playableAlbumTracks.map((t) => toQueueItemFromAlbumTrack(t));
            playFromQueue(queue, 0);
            toast(`Looping "${album.title}"`, "ok");
          }
        });
        headerActions.appendChild(loopAlbumBtn);
      } else if (tracks.length > 0) {
        const loadFirstBtn = document.createElement("button");
        loadFirstBtn.type = "button";
        loadFirstBtn.className = "btn-secondary btn-compact album-play-btn";
        loadFirstBtn.textContent = "✦ Load #01 Lyrics";
        loadFirstBtn.title = "Load first track prompt & lyrics into Create tab";
        loadFirstBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          loadAlbumTrackIntoStudio(tracks[0], false);
        });
        headerActions.appendChild(loadFirstBtn);
      }

      header.append(headerMeta, headerActions);
      section.appendChild(header);

      if (isAlbumNoteOpen) {
        const albEditor = createInlineNoteEditor({
          editorKey: albumEditorKey,
          initialText: album.review_notes || "",
          placeholder: `Add update notes for album "${album.title}" (concept, mix, vocal direction, tracks to redo)...`,
          onSave: (txt) => saveAlbumReview(album.id, { notes: txt }),
          onClose: () => {
            state.openNoteEditors.delete(albumEditorKey);
            renderAlbumList();
          },
        });
        albEditor.classList.add("album-note-editor");
        section.appendChild(albEditor);
      }

      if (!isCollapsed) {
        const tracksWrap = document.createElement("div");
        tracksWrap.className = "album-tracks";

        tracks.forEach((track) => {
          const hasAudio = track.has_audio !== false;
          const versions = track.versions || {};
          const activeVer = hasAudio ? resolveTrackVersion(track) : null;
          const gkey = trackGroupKey(track);
          const trackKey = hasAudio ? `album:${track.album_id}/${activeVer.track_id}` : `album:${track.id}`;
          const isGroupCurrent =
            hasAudio &&
            state.currentTrack &&
            (state.currentTrack.id === trackKey || state.currentTrack.groupKey === gkey);
          const isPlaying = isGroupCurrent && !audioEl.paused;

          const reviewKey = track.review_key || track.txt_stem || track.track_id;
          const trackEditorKey = `track:${track.album_id}/${reviewKey}`;
          const isTrackNoteOpen = state.openNoteEditors.has(trackEditorKey);
          const trStateMeta = getReviewStateMeta(track.review_state);

          const card = document.createElement("div");
          card.className =
            "song-card" +
            (isGroupCurrent ? " playing" : "") +
            (!hasAudio ? " draft-card" : "") +
            (trStateMeta.cardCls ? ` ${trStateMeta.cardCls}` : "");
          card.dataset.trackKey = trackKey;

          const playSpecificVersion = (verKey) => {
            state.selectedTrackVersion[gkey] = verKey;
            const targetVer = resolveTrackVersion(track, verKey);
            const targetItemId = `album:${track.album_id}/${targetVer.track_id}`;
            if (state.currentTrack && state.currentTrack.id === targetItemId) {
              togglePlayPause();
              return;
            }
            const queue = visiblePlayableTracks.map((t) =>
              trackGroupKey(t) === gkey ? toQueueItemFromAlbumTrack(t, verKey) : toQueueItemFromAlbumTrack(t)
            );
            const startIdx = Math.max(0, queue.findIndex((item) => item.id === targetItemId));
            playFromQueue(queue, startIdx);
          };

          const playBtn = document.createElement("button");
          playBtn.type = "button";
          if (hasAudio) {
            playBtn.className = "play-circle";
            playBtn.textContent = isPlaying ? "❚❚" : "▶";
            playBtn.title = isPlaying
              ? "Pause"
              : `Play ${activeVer.key === "mac" || activeVer.key === "win" ? platformLabel(activeVer.key) + " version" : "track"}`;
            playBtn.addEventListener("click", () => {
              if (isGroupCurrent && state.currentTrack.id === trackKey) {
                togglePlayPause();
              } else {
                playSpecificVersion(activeVer.key);
              }
            });
          } else {
            playBtn.className = "play-circle draft-circle";
            playBtn.textContent = "✦";
            playBtn.title = "Load lyrics & prompt into Create tab to generate";
            playBtn.addEventListener("click", () => loadAlbumTrackIntoStudio(track, false));
          }

          const info = document.createElement("div");
          info.className = "song-info";
          const numPrefix = track.track_num != null ? String(track.track_num).padStart(2, "0") : null;
          const displayGenIso = (activeVer && activeVer.generated_at) || track.generated_at || track.created_at;
          const trackGenShort = fmtTimestamp(displayGenIso, false);
          const trackGenFull = fmtTimestamp(displayGenIso, true);
          const durSec = activeVer ? activeVer.audio_seconds : track.audio_seconds;
          const fmtName = activeVer ? activeVer.format : track.format;
          const sizeMb = activeVer ? activeVer.file_size_mb : track.file_size_mb;
          const flacUrl = (activeVer && activeVer.flac_url) || track.flac_url;
          const flacSizeMb = (activeVer && activeVer.flac_size_mb) || track.flac_size_mb;
          const isTruncated = Boolean(activeVer ? activeVer.truncated : track.truncated);
          info.innerHTML = `
            <div class="song-title-line">
              ${numPrefix ? `<span class="track-num mono">#${numPrefix}</span>` : ""}
              <span class="song-title"></span>
              <span class="track-timestamp mono" title=""></span>
            </div>
            <div class="song-style"></div>
            <div class="badges-row">
              ${
                hasAudio
                  ? `<span class="badge badge-accent mono">${fmtTime(durSec)}</span>`
                  : '<span class="badge badge-draft">Prompt Ready</span>'
              }
              ${
                hasAudio && isTruncated
                  ? '<span class="badge badge-truncated" title="Hit max_tokens ceiling before song ending — load into Create (9000 tok) to render full ending">⚠ Truncated</span>'
                  : ""
              }
              ${track.bpm ? `<span class="badge mono">${track.bpm}</span>` : ""}
              ${track.key ? `<span class="badge mono">${track.key}</span>` : ""}
              ${track.language ? `<span class="badge">${track.language}</span>` : ""}
              ${track.instrumental ? '<span class="badge">Instrumental</span>' : ""}
              ${track.has_abc ? '<span class="badge">ABC Score</span>' : ""}
              ${
                hasAudio
                  ? `<span class="badge mono">${fmtName} · ${sizeMb} MB</span>`
                  : `<span class="badge mono">${track.ode_steps || 32} steps · ${track.max_tokens || 9000} tok</span>`
              }
              ${
                hasAudio && flacUrl
                  ? `<a class="badge badge-accent mono flac-badge-link" href="${flacUrl}" download title="Web Player streams lossless 24-bit/48kHz FLAC from albums/flac/ — click to download FLAC">⬇ FLAC 24-bit${flacSizeMb ? ` · ${flacSizeMb} MB` : ""}</a>`
                  : ""
              }
            </div>`;
          info.querySelector(".song-title").textContent = track.title;
          const trTsEl = info.querySelector(".track-timestamp");
          trTsEl.textContent = hasAudio ? `🕒 ${trackGenShort}` : "✦ Draft";
          trTsEl.title = hasAudio ? `Generated: ${trackGenFull}` : `Prompt prepared: ${trackGenFull}`;
          info.querySelector(".song-style").textContent = track.genre || track.style || album.artist;

          const showPlatformRow =
            hasAudio && Boolean(versions.mac || versions.win || versions.linux || Object.keys(versions).length > 1);
          if (showPlatformRow) {
            const verRow = document.createElement("div");
            verRow.className = "version-switch-row";
            const counterpartAct = getCounterpartAction(track);

            ["mac", "win"].forEach((pkey) => {
              const ver = versions[pkey];
              if (!ver) return;
              const btn = document.createElement("button");
              btn.type = "button";
              const icon = platformIcon(pkey);
              const lbl = platformLabel(pkey);
              const isVerActive = activeVer && activeVer.key === pkey;
              const isVerPlaying =
                isGroupCurrent && state.currentTrack.versionKey === pkey && !audioEl.paused;
              btn.className =
                `ver-pill ver-${pkey}` +
                (isVerActive ? " active" : "") +
                (isVerPlaying ? " playing" : "");
              btn.textContent = `${isVerPlaying ? "❚❚" : "▶"} ${icon} ${lbl} · ${fmtTime(ver.audio_seconds)}`;
              btn.title = `Listen to ${lbl} version (${ver.track_id})`;
              btn.addEventListener("click", () => playSpecificVersion(pkey));
              verRow.appendChild(btn);
            });

            if (counterpartAct) {
              const cpBtn = document.createElement("button");
              cpBtn.type = "button";
              cpBtn.disabled = !counterpartAct.enabled;
              cpBtn.className =
                "ver-pill " +
                (counterpartAct.enabled ? "ver-counterpart-active" : "ver-counterpart-disabled");
              cpBtn.textContent = counterpartAct.label;
              cpBtn.title = counterpartAct.tooltip;
              if (counterpartAct.enabled) {
                cpBtn.addEventListener("click", () =>
                  triggerCounterpartGeneration(track.album_id, counterpartAct.sourceVer.track_id)
                );
              }
              verRow.appendChild(cpBtn);
            }

            if (versions.default) {
              const ver = versions.default;
              const isVerActive = activeVer && activeVer.key === "default";
              const isVerPlaying =
                isGroupCurrent && state.currentTrack.versionKey === "default" && !audioEl.paused;
              const origBtn = document.createElement("button");
              origBtn.type = "button";
              origBtn.className =
                "ver-pill ver-default" +
                (isVerActive ? " active" : "") +
                (isVerPlaying ? " playing" : "");
              origBtn.textContent = `${isVerPlaying ? "❚❚" : "▶"} ♫ Orig · ${fmtTime(ver.audio_seconds)}`;
              origBtn.title = `Listen to un-suffixed version (${ver.track_id})`;
              origBtn.addEventListener("click", () => playSpecificVersion("default"));
              verRow.appendChild(origBtn);
            }

            info.appendChild(verRow);
          }

          if (track.review_notes && !isTrackNoteOpen) {
            const noteBanner = document.createElement("div");
            noteBanner.className = "review-note-banner";
            noteBanner.title = "Click to edit song update notes";
            noteBanner.textContent = `📝 ${track.review_notes}`;
            noteBanner.addEventListener("click", () => {
              state.openNoteEditors.add(trackEditorKey);
              renderAlbumList();
              const ta = list.querySelector(`textarea[data-editor-key="${CSS.escape(trackEditorKey)}"]`);
              if (ta) ta.focus();
            });
            info.appendChild(noteBanner);
          }

          if (isTrackNoteOpen) {
            const trEditor = createInlineNoteEditor({
              editorKey: trackEditorKey,
              initialText: track.review_notes || "",
              placeholder: `Add update notes for "${track.title}" (lyrics wording, rhythm, vocal style, solo, steps)...`,
              onSave: (txt) => saveTrackReview(track.album_id, reviewKey, { notes: txt }, track.title),
              onClose: () => {
                state.openNoteEditors.delete(trackEditorKey);
                renderAlbumList();
              },
            });
            info.appendChild(trEditor);
          }

          const actions = document.createElement("div");
          actions.className = "song-actions";

          const trStateSelect = createStateSelectEl(
            track.review_state || "",
            `Set mark / state for "${track.title}"`,
            (val) => saveTrackReview(track.album_id, reviewKey, { state: val }, track.title)
          );

          const trNoteBtn = document.createElement("button");
          trNoteBtn.type = "button";
          trNoteBtn.className = "btn-icon btn-note-icon" + (track.review_notes ? " has-note" : "");
          trNoteBtn.textContent = "📝";
          trNoteBtn.title = track.review_notes
            ? `Edit update notes:\n${track.review_notes}`
            : `Add update notes for "${track.title}"`;
          trNoteBtn.addEventListener("click", () => {
            if (state.openNoteEditors.has(trackEditorKey)) {
              delete state.noteDrafts[trackEditorKey];
              state.openNoteEditors.delete(trackEditorKey);
              renderAlbumList();
            } else {
              state.openNoteEditors.add(trackEditorKey);
              renderAlbumList();
              const ta = list.querySelector(`textarea[data-editor-key="${CSS.escape(trackEditorKey)}"]`);
              if (ta) ta.focus();
            }
          });

          const inspectBtn = document.createElement("button");
          inspectBtn.type = "button";
          inspectBtn.className = "btn-icon";
          inspectBtn.title = "Inspect Lyrics, Versions, Concept & Style Prompt";
          inspectBtn.textContent = "☰";
          inspectBtn.addEventListener("click", () => openAlbumTrackModal(track, activeVer ? activeVer.key : null));

          const moveBtns = [];
          if (track.album_id !== "examples") {
            const toExamplesBtn = document.createElement("button");
            toExamplesBtn.type = "button";
            toExamplesBtn.className = "btn-move btn-move-examples";
            toExamplesBtn.textContent = "→ Examples";
            toExamplesBtn.title = `Move "${track.title}" into examples/`;
            toExamplesBtn.addEventListener("click", () =>
              moveSongToTarget(track.album_id, reviewKey, "examples", track.title)
            );
            moveBtns.push(toExamplesBtn);
          }

          const trDeleteBtn = document.createElement("button");
          trDeleteBtn.type = "button";
          trDeleteBtn.className = "btn-icon btn-delete-icon";
          trDeleteBtn.textContent = "🗑";
          trDeleteBtn.title = `Remove "${track.title}" from albums/${track.album_id}`;
          trDeleteBtn.addEventListener("click", () =>
            removeSongFromAlbum(track.album_id, reviewKey, track.title)
          );

          const loadLabel = track.instrumental ? "✦ Load Prompt" : "✦ Load Lyrics";
          if (hasAudio) {
            const loadBtn = document.createElement("button");
            loadBtn.type = "button";
            loadBtn.className = "btn-secondary btn-compact";
            loadBtn.title = `Load lyrics & style into Create tab (generates _${getHostPlatformTag()} version)`;
            loadBtn.textContent = loadLabel;
            loadBtn.addEventListener("click", () => loadAlbumTrackIntoStudio(track, false));

            const wipeBtn = document.createElement("button");
            wipeBtn.type = "button";
            wipeBtn.className = "btn-wipe btn-compact";
            const isTrackGenerating = Boolean(
              state.job &&
                state.job.status === "running" &&
                state.job.params &&
                state.job.params.album_id === track.album_id &&
                state.job.params.track_stem === (track.txt_stem || reviewKey)
            );
            wipeBtn.disabled = isTrackGenerating;
            wipeBtn.textContent = "↺ Wipe";
            wipeBtn.title = `Wipe generated melody & audio for "${track.title}" (removes previous generation results so ⚡ Generate becomes available)`;
            wipeBtn.addEventListener("click", () =>
              wipeSongInAlbum(track.album_id, reviewKey, track.title)
            );

            const dlLink = document.createElement("a");
            dlLink.className = "btn-icon";
            dlLink.href = activeVer.audio_url;
            dlLink.download = `${track.album_id}-${activeVer.track_id}`;
            dlLink.title = `Download ${activeVer.label} (${activeVer.format})`;
            dlLink.textContent = "↓";
            actions.append(trStateSelect, trNoteBtn, ...moveBtns, loadBtn, wipeBtn, inspectBtn, dlLink, trDeleteBtn);
          } else {
            const genDraftBtn = document.createElement("button");
            genDraftBtn.type = "button";
            genDraftBtn.className = "btn-batch btn-compact";
            genDraftBtn.disabled = gpuBusyNow || !modelsReadyNow;
            genDraftBtn.textContent = `⚡ ${platformIcon(hostPlatNow)} Generate`;
            genDraftBtn.title = gpuBusyNow
              ? "GPU is currently busy"
              : !modelsReadyNow
              ? "Download YuE2-3B weights first"
              : `Generate "${track.title}" from zero (_${hostPlatNow}) using its .txt prompt`;
            genDraftBtn.addEventListener("click", () =>
              triggerSingleDraftGeneration(track.album_id, reviewKey, track.title)
            );

            const loadBtn = document.createElement("button");
            loadBtn.type = "button";
            loadBtn.className = "btn-secondary btn-compact btn-load-draft";
            loadBtn.title = `Load lyrics & style into Create tab (generates _${getHostPlatformTag()})`;
            loadBtn.textContent = loadLabel;
            loadBtn.addEventListener("click", () => loadAlbumTrackIntoStudio(track, false));
            actions.append(trStateSelect, trNoteBtn, ...moveBtns, genDraftBtn, loadBtn, inspectBtn, trDeleteBtn);
          }

          card.append(playBtn, info, actions);
          tracksWrap.appendChild(card);
        });

        section.appendChild(tracksWrap);
      }
      list.appendChild(section);
    });

    if (focusedEditorKey) {
      const restored = list.querySelector(`textarea[data-editor-key="${CSS.escape(focusedEditorKey)}"]`);
      if (restored) {
        restored.focus();
        if (focusedSelStart !== null && focusedSelEnd !== null) {
          try {
            restored.setSelectionRange(focusedSelStart, focusedSelEnd);
          } catch (_) {}
        }
      }
    }
  }

  // --- Audio Analysis & Transcription ---
  function getFileExt(name) {
    const m = String(name || "").match(/\.[^/.]+$/);
    return m ? m[0].toLowerCase() : "";
  }

  function setSelectedFile(file) {
    if (!file) return;
    state.selectedFile = file;
    const sizeMb = (file.size / (1024 * 1024)).toFixed(2);
    const ext = getFileExt(file.name);
    const hwLabel = state.system && state.system.backend === "torch" ? "NVIDIA CUDA" : "Apple Silicon MLX";
    $("dropTitle").textContent = file.name;
    if (ext === ".weba" || ext === ".webm") {
      $("dropSub").textContent = `${sizeMb} MB · Auto-converts ${ext} → 320 kbps MP3 & analyzes locally (${hwLabel})`;
    } else {
      $("dropSub").textContent = `${sizeMb} MB · Ready to analyze locally (${hwLabel})`;
    }
    if (!$("analysisTitle").value.trim()) {
      $("analysisTitle").value = file.name.replace(/\.[^/.]+$/, "");
    }
    syncAnalyzeButton();
  }

  function syncAnalyzeButton() {
    const btn = $("analyzeBtn");
    const txt = $("analyzeBtnText");
    const analyzing = state.analysisJob && state.analysisJob.status === "running";
    const generating = state.job && state.job.status === "running";
    const depsReady = !(state.system && state.system.analysis && state.system.analysis.ready === false);
    const ffmpegReady = !(state.system && state.system.analysis && state.system.analysis.ffmpeg === null);
    const ext = state.selectedFile ? getFileExt(state.selectedFile.name) : "";

    if (analyzing) {
      btn.disabled = true;
      txt.textContent = state.system && state.system.backend === "torch" ? "Analyzing Audio on CUDA..." : "Analyzing Audio on MLX...";
    } else if (generating) {
      btn.disabled = true;
      txt.textContent = "GPU Busy (Generating Song)...";
    } else if (!depsReady) {
      btn.disabled = true;
      txt.textContent = "Install ffmpeg / transcription extras first";
    } else if (!state.selectedFile) {
      btn.disabled = true;
      txt.textContent = "Select an Audio File to Analyze";
    } else {
      btn.disabled = false;
      const autoNote = ext === ".weba" || ext === ".webm" ? " (auto → MP3)" : "";
      txt.textContent = `Analyze "${state.selectedFile.name}"${autoNote}`;
    }

    const convBtn = $("convertMp3Btn");
    const convTxt = $("convertMp3BtnText");
    if (convBtn && convTxt) {
      const showConvert = Boolean(state.selectedFile && ext !== ".mp3");
      convBtn.classList.toggle("hidden", !showConvert);
      convBtn.disabled = Boolean(state.convertingMp3 || !ffmpegReady);
      convTxt.textContent = state.convertingMp3 ? "Converting to MP3..." : "⇄ Convert to MP3 ↓";
    }
  }

  async function convertSelectedFileToMp3() {
    if (!state.selectedFile || state.convertingMp3) return;
    const file = state.selectedFile;
    state.convertingMp3 = true;
    syncAnalyzeButton();
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("bitrate", "320k");
      const resp = await fetch("/api/analyses/convert-mp3", { method: "POST", body: fd });
      if (!resp.ok) {
        let msg = `MP3 conversion failed (${resp.status})`;
        try {
          const errJson = await resp.json();
          if (errJson && errJson.detail) msg = errJson.detail;
        } catch (_) {}
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const stem = file.name.replace(/\.[^/.]+$/, "") || "converted";
      const outName = `${stem}.mp3`;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = outName;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      toast(`Converted and downloaded "${outName}" (320 kbps MP3)`, "ok");
    } catch (err) {
      toast(err.message || "MP3 conversion failed", "error");
    } finally {
      state.convertingMp3 = false;
      syncAnalyzeButton();
    }
  }

  function renderAnalysisJob(job) {
    state.analysisJob = job;
    const panel = $("analysisJobPanel");
    if (!job || job.status === "idle") {
      panel.classList.add("hidden");
      syncAnalyzeButton();
      syncGenerateButton();
      return;
    }

    panel.classList.remove("hidden");
    const isRunning = job.status === "running";
    $("analysisJobTitle").textContent = job.title || "Analyzing Audio";
    $("analysisJobStage").textContent = job.stage_label || job.status;
    $("analysisJobElapsed").textContent = `${(job.elapsed_seconds ?? 0).toFixed(1)}s`;
    $("analysisJobPct").textContent = `${job.percent ?? 0}%`;
    $("analysisJobBar").style.width = `${job.percent ?? 0}%`;
    $("analysisEq").classList.toggle("paused", !isRunning);
    $("cancelAnalysisBtn").classList.toggle("hidden", !isRunning);

    const bits = [];
    if (job.windows) bits.push(`Window ${job.window}/${job.windows}`);
    if (job.tokens) bits.push(`${job.tokens} events`);
    const backendName = state.system && state.system.backend === "torch" ? "PyTorch CUDA" : "MLX";
    $("analysisJobMetrics").textContent = bits.join(" · ") || (isRunning ? `SheetSage2 + MERT-v2 (${backendName})` : job.status);

    const errEl = $("analysisJobError");
    if (job.status === "failed" && job.error) {
      errEl.textContent = job.error;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }

    syncAnalyzeButton();
    syncGenerateButton();
  }

  async function submitAnalyze(e) {
    e.preventDefault();
    if (!state.selectedFile || $("analyzeBtn").disabled) return;
    const fd = new FormData();
    fd.append("file", state.selectedFile);
    fd.append("title", $("analysisTitle").value.trim());
    fd.append("task", $("analysisTask").value);
    fd.append("max_seconds", $("analysisMaxSec").value);

    try {
      const job = await api("/api/analyses/upload", { method: "POST", body: fd });
      renderAnalysisJob(job);
      toast(`Started analyzing "${state.selectedFile.name}"`, "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function refreshAnalyses(selectId = null) {
    try {
      const data = await api("/api/analyses");
      state.analyses = data.analyses || [];
      renderAnalysesList();
      if (selectId) {
        await loadAnalysisDetail(selectId);
      } else if (!state.selectedAnalysis && state.analyses.length > 0) {
        await loadAnalysisDetail(state.analyses[0].id);
      }
    } catch (err) {
      console.error(err);
    }
  }

  function renderAnalysesList() {
    $("analysesCount").textContent = String(state.analyses.length);
    const list = $("analysesList");
    if (!state.analyses.length) {
      list.innerHTML = `<div class="empty-state compact-empty"><p class="muted">No analyzed tracks yet.</p></div>`;
      return;
    }
    list.innerHTML = "";
    state.analyses.forEach((item) => {
      const active = state.selectedAnalysis && state.selectedAnalysis.id === item.id;
      const card = document.createElement("div");
      card.className = "song-card" + (active ? " playing" : "");
      card.style.cursor = "pointer";
      card.addEventListener("click", () => loadAnalysisDetail(item.id));

      const info = document.createElement("div");
      info.className = "song-info";
      info.innerHTML = `
        <div class="song-title"></div>
        <div class="badges-row">
          <span class="badge badge-accent mono">${item.bpm ? item.bpm + " BPM" : "—"}</span>
          <span class="badge mono">${item.key || "—"}</span>
          <span class="badge mono">${fmtTime(item.duration_seconds)}</span>
          <span class="badge">${item.chord_count} chords</span>
        </div>`;
      info.querySelector(".song-title").textContent = item.title;

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-icon";
      delBtn.title = "Delete analysis";
      delBtn.textContent = "🗑";
      delBtn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        if (!confirm(`Delete analysis "${item.title}"?`)) return;
        await api(`/api/analyses/${encodeURIComponent(item.id)}`, { method: "DELETE" });
        if (state.selectedAnalysis && state.selectedAnalysis.id === item.id) {
          state.selectedAnalysis = null;
          $("analysisResultView").classList.add("hidden");
          $("analysisEmptyInspector").classList.remove("hidden");
        }
        await refreshAnalyses();
      });

      card.append(info, delBtn);
      list.appendChild(card);
    });
  }

  const STRUCT_COLORS = {
    intro: "#60a5fa",
    verse: "#34d399",
    chorus: "#f59e0b",
    bridge: "#fb7185",
    outro: "#a78bfa",
    instrumental: "#38bdf8",
    solo: "#f472b6",
  };

  function structColor(label) {
    const low = (label || "").toLowerCase();
    for (const [k, col] of Object.entries(STRUCT_COLORS)) {
      if (low.includes(k)) return col;
    }
    return "#94a3b8";
  }

  async function loadAnalysisDetail(analysisId) {
    try {
      const detail = await api(`/api/analyses/${encodeURIComponent(analysisId)}`);
      state.selectedAnalysis = detail;
      renderAnalysesList();

      $("analysisEmptyInspector").classList.add("hidden");
      $("analysisResultView").classList.remove("hidden");

      $("resTitle").textContent = detail.title;
      const fileCountStr = detail.file_count ? ` · ${detail.file_count} files` : "";
      const convBadge = detail.converted_from ? ` (auto-converted from ${detail.converted_from} → MP3)` : "";
      $("resSub").textContent = `${detail.source_filename || "Audio"}${convBadge} · analyzed in ${detail.elapsed_seconds}s (${detail.task})${fileCountStr}`;
      if ($("recordPathHint")) {
        $("recordPathHint").textContent = detail.record_path ? `${detail.record_path}/` : `analyses/${detail.id}/`;
      }
      $("resPlayBtn").classList.toggle("hidden", !detail.audio_url);

      $("kpiBpm").textContent = detail.bpm ? `${detail.bpm} BPM` : "—";
      $("kpiKey").textContent = detail.key || "—";
      $("kpiMeter").textContent = detail.meter || "—";
      $("kpiDuration").textContent = fmtTime(detail.duration_seconds);
      $("kpiChords").textContent = String((detail.chords || []).length);
      $("kpiNotes").textContent = String(detail.melody_notes || 0);

      // Structure timeline
      const tl = $("structureTimeline");
      const legend = $("structureLegend");
      tl.innerHTML = "";
      legend.innerHTML = "";
      const structs = detail.structures || [];
      const dur = Math.max(1, detail.duration_seconds || 1);
      if (structs.length) {
        structs.forEach((seg) => {
          const pct = Math.max(3, ((seg.end - seg.start) / dur) * 100);
          const div = document.createElement("div");
          div.className = "struct-seg";
          div.style.width = `${pct}%`;
          div.style.background = structColor(seg.label);
          div.textContent = seg.label;
          div.title = `${seg.label} (${fmtTime(seg.start)} – ${fmtTime(seg.end)})`;
          div.addEventListener("click", () => seekAnalysisAudio(detail, seg.start));
          tl.appendChild(div);

          const tag = document.createElement("span");
          tag.className = "badge mono";
          tag.textContent = `${fmtTime(seg.start)} ${seg.label}`;
          legend.appendChild(tag);
        });
      } else {
        tl.innerHTML = `<div class="muted" style="padding:8px 12px;font-size:12px">No structure segments detected</div>`;
      }

      // Chords grid
      const cg = $("chordsGrid");
      cg.innerHTML = "";
      const chords = (detail.chords || []).filter((c) => c.label && c.label !== "N" && c.label !== "X");
      $("chordCountHint").textContent = `${chords.length} chords`;
      if (chords.length) {
        chords.forEach((c) => {
          const pill = document.createElement("button");
          pill.type = "button";
          pill.className = "chord-pill";
          pill.innerHTML = `<span class="chord-time">${fmtTime(c.start)}</span><span class="chord-name"></span>`;
          pill.querySelector(".chord-name").textContent = c.label;
          pill.addEventListener("click", () => seekAnalysisAudio(detail, c.start));
          cg.appendChild(pill);
        });
      } else {
        cg.innerHTML = `<span class="muted">No chords extracted (use Full Analysis mode for chord recognition).</span>`;
      }

      // Export links (Full Record ZIP + Source Audio + All Outputs)
      const ex = $("exportButtons");
      ex.innerHTML = "";

      if (detail.archive_url) {
        const zipLink = document.createElement("a");
        zipLink.className = "btn-primary btn-compact";
        zipLink.href = detail.archive_url;
        zipLink.download = `${detail.id}.zip`;
        zipLink.textContent = "📦 Full Record (.zip) ↓";
        zipLink.title = "Download complete self-contained record (source audio + all analysis outputs)";
        ex.appendChild(zipLink);
      }

      if (detail.has_source_audio && detail.audio_url) {
        const srcLink = document.createElement("a");
        srcLink.className = "btn-secondary";
        srcLink.href = detail.audio_url;
        srcLink.download = detail.download_filename || detail.source_filename || detail.source_audio_file || `${detail.id}-source`;
        srcLink.textContent = `Source (${detail.source_audio_file || "audio"}) ↓`;
        ex.appendChild(srcLink);
      }

      const midiLabels = {
        "transcription.mid": "Full MIDI (.mid)",
        "melody.mid": "Melody (.mid)",
        "melody_vocal.mid": "Vocal Melody (.mid)",
        "melody_instrumental.mid": "Inst. Melody (.mid)",
        "chords.mid": "Chords (.mid)",
      };
      const labLabels = {
        "chord.lab": "Chords (.lab)",
        "key.lab": "Key (.lab)",
        "structure.lab": "Structure (.lab)",
        "beat.lab": "Beats (.lab)",
        "downbeat.lab": "Downbeats (.lab)",
        "melody_full.lab": "Melody Notes (.lab)",
        "melody_vocal.lab": "Vocal Notes (.lab)",
        "melody_instrumental.lab": "Inst. Notes (.lab)",
        "rhythm_events.lab": "Rhythm (.lab)",
      };
      const dataLabels = {
        "README.md": "README (.md)",
        "result.json": "Result (.json)",
        "studio_meta.json": "Manifest (.json)",
        "events.json": "Events (.json)",
        "events.tsv": "Events (.tsv)",
        "playback.json": "Playback (.json)",
        "windows.json": "Windows (.json)",
      };

      const files = [
        ...(detail.has_abc ? [["score.abc", "ABC Score (.abc)"]] : []),
        ...(detail.midi_files || []).map((f) => [f, midiLabels[f] || f]),
        ...(detail.lab_files || ["chord.lab", "structure.lab"]).map((f) => [f, labLabels[f] || f]),
        ...(detail.data_files || []).map((f) => [f, dataLabels[f] || f]),
      ];
      files.forEach(([fname, label]) => {
        const a = document.createElement("a");
        a.className = "btn-secondary";
        a.href = `/api/analyses/${encodeURIComponent(detail.id)}/file/${ fname.split("/").map(encodeURIComponent).join("/") }`;
        a.download = `${detail.id}-${fname.replace(/\//g, "-")}`;
        a.textContent = `${label} ↓`;
        ex.appendChild(a);
      });

      // ABC score
      const hasAbc = Boolean(detail.abc && detail.abc.trim());
      $("resAbcBlock").classList.toggle("hidden", !hasAbc);
      if (hasAbc) $("resAbcCode").textContent = detail.abc;
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function seekAnalysisAudio(detail, seconds) {
    if (!detail.audio_url) return;
    const trackId = `analysis:${detail.id}`;
    if (!state.currentTrack || state.currentTrack.id !== trackId) {
      playTrack({
        id: trackId,
        title: detail.title,
        subtitle: `Analyzed Audio · ${detail.bpm || "--"} BPM · Key ${detail.key || "--"}`,
        audio_url: detail.audio_url,
        download_name: detail.download_filename || detail.source_filename || `${detail.id}.audio`,
      }).then(() => {
        audioEl.currentTime = seconds;
      });
    } else {
      audioEl.currentTime = seconds;
      if (audioEl.paused) audioEl.play().catch(() => {});
    }
  }

  function loadAnalysisIntoCoverComposer() {
    const d = state.selectedAnalysis;
    if (!d) return;
    const styleHints = [];
    if (d.key) styleHints.push(`Key of ${d.key}`);
    if (d.bpm) styleHints.push(`${Math.round(d.bpm)} BPM`);
    styleHints.push("modern studio arrangement, expressive vocals");

    const sectionLyrics = (d.structures || [])
      .map((s) => `[${s.label.charAt(0).toUpperCase() + s.label.slice(1)}]`)
      .join("\n\n");

    applyPreset({
      name: `${d.title} (Cover)`,
      title: `${d.title} (YuE2 Cover)`,
      style: styleHints.join(", "),
      lyrics: sectionLyrics || "[Verse]\nWrite new lyrics or toggle Instrumental for an instrumental cover...\n\n[Chorus]\n...",
      cot: d.task === "full" ? "full" : "melody",
      ode_steps: 8,
      precision: "8bit",
      abc: d.abc || "",
    });
    switchTab("create");
    toast("Loaded extracted ABC score & tempo into Composer! Choose a new genre/style and generate.", "ok");
  }

  // --- Video/Audio Lyrics & Backing Vocals Tab ---
  function syncLyricsSubmitButton() {
    const btn = $("lyricsSubmitBtn");
    const txt = $("lyricsSubmitBtnText");
    if (!btn || !txt) return;
    const busy =
      (state.lyricsJob && state.lyricsJob.status === "running") ||
      (state.analysisJob && state.analysisJob.status === "running") ||
      (state.job && state.job.status === "running");
    const ready = !(state.system && state.system.lyrics && state.system.lyrics.ready === false);
    btn.disabled = busy || !ready || !state.selectedLyricsFile;
    if (busy) {
      txt.textContent = "GPU Busy — Please Wait...";
    } else if (!state.selectedLyricsFile) {
      txt.textContent = "Select a Video or Audio File";
    } else {
      txt.textContent = "Extract Audio & Transcribe Lyrics";
    }
  }

  function setSelectedLyricsFile(file) {
    state.selectedLyricsFile = file;
    const dz = $("lyricsDropZone");
    if (file) {
      if (dz) dz.classList.add("has-file");
      if ($("lyricsDropTitle")) $("lyricsDropTitle").textContent = file.name;
      if ($("lyricsDropSub")) {
        const mb = (file.size / (1024 * 1024)).toFixed(2);
        $("lyricsDropSub").textContent = `${mb} MB · Ready to extract audio & transcribe`;
      }
      if ($("lyricsTrackTitle") && !$("lyricsTrackTitle").value.trim()) {
        $("lyricsTrackTitle").value = file.name.replace(/\.[^.]+$/, "");
      }
    } else {
      if (dz) dz.classList.remove("has-file");
      if ($("lyricsDropTitle")) {
        $("lyricsDropTitle").textContent = "Drop an MP4 video or audio file here, or click to browse";
      }
      if ($("lyricsDropSub")) {
        $("lyricsDropSub").textContent = "Supports MP4, MKV, MOV, WEBM, MP3, WAV, FLAC, M4A, OGG, OPUS";
      }
    }
    syncLyricsSubmitButton();
  }

  async function submitLyricsUpload(ev) {
    ev.preventDefault();
    if (!state.selectedLyricsFile) return;
    const fd = new FormData();
    fd.append("file", state.selectedLyricsFile);
    fd.append("title", ($("lyricsTrackTitle") && $("lyricsTrackTitle").value.trim()) || "");
    fd.append("language", ($("lyricsLanguage") && $("lyricsLanguage").value) || "auto");
    fd.append("separation_mode", ($("lyricsSeparationMode") && $("lyricsSeparationMode").value) || "lead_backing");
    fd.append("whisper_model", ($("lyricsWhisperModel") && $("lyricsWhisperModel").value) || "large-v3-turbo");
    fd.append("max_seconds", ($("lyricsMaxSec") && $("lyricsMaxSec").value) || "");
    try {
      const btn = $("lyricsSubmitBtn");
      if (btn) btn.disabled = true;
      if ($("lyricsSubmitBtnText")) $("lyricsSubmitBtnText").textContent = "Uploading...";
      const res = await fetch("/api/lyrics/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Upload failed");
      renderLyricsJob(data);
      toast(`Started lyrics transcription for "${data.title}"`, "info");
    } catch (err) {
      toast(err.message, "error");
      syncLyricsSubmitButton();
    }
  }

  function renderLyricsJob(job) {
    state.lyricsJob = job;
    const panel = $("lyricsJobPanel");
    if (!panel) return;
    const isRunning = job && job.status === "running";
    const show = Boolean(job && job.status && job.status !== "idle");
    panel.classList.toggle("hidden", !show);
    if (show) {
      $("lyricsJobTitle").textContent = job.title || "Transcribing...";
      $("lyricsJobStage").textContent = job.stage_label || job.stage || "";
      $("lyricsJobElapsed").textContent = `${(job.elapsed_seconds || 0).toFixed(1)}s`;
      $("lyricsJobMetrics").textContent = job.detail || "";
      const pct = Math.max(0, Math.min(100, Math.round(job.progress || 0)));
      $("lyricsJobPct").textContent = `${pct}%`;
      $("lyricsJobBar").style.width = `${pct}%`;
      $("lyricsEq").classList.toggle("paused", !isRunning);
      $("cancelLyricsBtn").classList.toggle("hidden", !isRunning);
      const errEl = $("lyricsJobError");
      if (job.error) {
        errEl.textContent = job.error;
        errEl.classList.remove("hidden");
      } else {
        errEl.classList.add("hidden");
      }
    }
    syncLyricsSubmitButton();
    syncAnalyzeButton();
  }

  async function refreshLyrics(selectId = null) {
    try {
      const data = await api("/api/lyrics");
      state.lyricsList = data.transcripts || [];
      if ($("lyricsCount")) $("lyricsCount").textContent = String(state.lyricsList.length);
      renderLyricsList();
      if (selectId) {
        await loadLyricsDetail(selectId);
      } else if (!state.selectedLyrics && state.lyricsList.length > 0) {
        await loadLyricsDetail(state.lyricsList[0].id);
      }
    } catch (err) {
      console.error("Failed to refresh lyrics:", err);
    }
  }

  function renderLyricsList() {
    const list = $("lyricsList");
    if (!list) return;
    list.innerHTML = "";
    if (!state.lyricsList.length) {
      list.innerHTML = `<div class="empty-state compact-empty"><p class="muted">No transcribed tracks yet.</p></div>`;
      return;
    }
    state.lyricsList.forEach((item) => {
      const card = document.createElement("div");
      const active = state.selectedLyrics && state.selectedLyrics.id === item.id;
      card.className = `song-card compact-card${active ? " selected" : ""}`;
      card.addEventListener("click", () => loadLyricsDetail(item.id));

      const info = document.createElement("div");
      info.className = "song-info";
      const titleEl = document.createElement("div");
      titleEl.className = "song-title";
      titleEl.textContent = item.title;
      const metaEl = document.createElement("div");
      metaEl.className = "song-meta mono muted";
      const langStr = (item.language_detected || item.language_requested || "auto").toUpperCase();
      metaEl.textContent = `${langStr} · ${fmtTime(item.duration_seconds)} · ${item.lead_lines} lead / ${item.backing_lines} back`;
      info.append(titleEl, metaEl);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-icon btn-danger-ghost";
      delBtn.title = "Delete transcript";
      delBtn.textContent = "🗑";
      delBtn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        if (!confirm(`Delete transcript "${item.title}"?`)) return;
        await api(`/api/lyrics/${encodeURIComponent(item.id)}`, { method: "DELETE" });
        if (state.selectedLyrics && state.selectedLyrics.id === item.id) {
          state.selectedLyrics = null;
          $("lyricsResultView").classList.add("hidden");
          $("lyricsEmptyInspector").classList.remove("hidden");
        }
        await refreshLyrics();
      });

      card.append(info, delBtn);
      list.appendChild(card);
    });
  }

  function renderLyricsTimeline() {
    const container = $("lyricsTimeline");
    const detail = state.selectedLyrics;
    if (!container || !detail) return;
    container.innerHTML = "";

    const filter = state.lyricsFilter || "all";
    const segments = (detail.segments || []).filter((seg) => {
      const role = seg.role || "lead";
      if (filter === "lead") return role === "lead";
      if (filter === "backing") return role === "backing" || role === "backing_double";
      if (filter === "raw_all") return true;
      return role !== "backing_double";
    });

    if (!segments.length) {
      container.innerHTML = `<div class="muted" style="padding:10px;font-size:12.5px">No lyric lines match this filter.</div>`;
      return;
    }

    segments.forEach((seg) => {
      const role = seg.role || "lead";
      const row = document.createElement("button");
      row.type = "button";
      row.className = `lyrics-line role-${role}`;
      row.title = "Click to jump to this timestamp in the audio player";
      row.addEventListener("click", () => seekLyricsAudio(detail, seg.start));

      const timeEl = document.createElement("span");
      timeEl.className = "lyrics-time mono";
      timeEl.textContent = `${fmtTime(seg.start)}–${fmtTime(seg.end)}`;

      const badge = document.createElement("span");
      badge.className =
        "lyrics-role-badge " +
        (role === "backing" ? "badge-backing" : role === "backing_double" ? "badge-double" : "badge-lead");
      badge.textContent = role === "backing" ? "Back Vocal" : role === "backing_double" ? "Back Double" : "Lead";

      const textEl = document.createElement("span");
      textEl.className = "lyrics-text";
      textEl.textContent = seg.text;

      if (role === "lead" && seg.has_backing_double) {
        const dbl = document.createElement("span");
        dbl.className = "lyrics-double-tag";
        dbl.textContent = "+back vocal";
        textEl.appendChild(dbl);
      }

      row.append(timeEl, badge, textEl);
      container.appendChild(row);
    });
  }

  async function loadLyricsDetail(transcriptId) {
    try {
      const detail = await api(`/api/lyrics/${encodeURIComponent(transcriptId)}`);
      state.selectedLyrics = detail;
      state.lyricsActiveStem = detail.stems && detail.stems.source ? "source" : Object.keys(detail.stems || {})[0] || "source";
      renderLyricsList();

      $("lyricsEmptyInspector").classList.add("hidden");
      $("lyricsResultView").classList.remove("hidden");

      $("lyricsResTitle").textContent = detail.title;
      const modeLabels = {
        lead_backing: "Lead + Backing Split",
        vocals_only: "Vocals Only",
        none: "Direct Audio",
      };
      $("lyricsResSub").textContent =
        `${detail.source_filename || "Media"} · ${modeLabels[detail.separation_mode] || detail.separation_mode} · ${detail.elapsed_seconds}s`;
      if ($("lyricsRecordPathHint")) {
        $("lyricsRecordPathHint").textContent = detail.record_path ? `${detail.record_path}/` : "";
      }

      const langCode = (detail.language_detected || detail.language_requested || "—").toUpperCase();
      const probPct = detail.language_probability ? ` (${Math.round(detail.language_probability * 100)}%)` : "";
      $("lyricsKpiLang").textContent = `${langCode}${probPct}`;
      $("lyricsKpiDuration").textContent = fmtTime(detail.duration_seconds);
      $("lyricsKpiLead").textContent = String(detail.lead_lines || 0);
      $("lyricsKpiBacking").textContent = String(detail.backing_lines || 0);
      $("lyricsKpiDoubled").textContent = String(detail.doubled_lines || 0);
      $("lyricsKpiModel").textContent = detail.whisper_model || "—";

      // Stem player buttons
      const stemBar = $("lyricsStemBar");
      stemBar.innerHTML = "";
      const stemDefs = [
        ["source", "▶ Original Mix"],
        ["lead", "🎤 Lead Vocal Stem"],
        ["backing", "🎶 Back Vocal Stem"],
        ["vocals", "🔊 All Vocals"],
      ];
      stemDefs.forEach(([key, label]) => {
        if (!detail.stems || !detail.stems[key]) return;
        const b = document.createElement("button");
        b.type = "button";
        b.className = `btn-pill${state.lyricsActiveStem === key ? " active" : ""}`;
        b.textContent = label;
        b.addEventListener("click", () => {
          state.lyricsActiveStem = key;
          stemBar.querySelectorAll(".btn-pill").forEach((el) => el.classList.remove("active"));
          b.classList.add("active");
          playLyricsStem(detail, key, 0);
        });
        stemBar.appendChild(b);
      });

      renderLyricsTimeline();
      $("lyricsMarkedCode").textContent = detail.lyrics_marked || "(No lyrics detected)";

      // Exports
      const ex = $("lyricsExportButtons");
      ex.innerHTML = "";
      (detail.files || []).forEach((f) => {
        const a = document.createElement("a");
        a.className = "btn-secondary";
        a.href = f.url;
        a.download = `${detail.id}-${f.name}`;
        a.textContent = `${f.label} ↓`;
        ex.appendChild(a);
      });
      stemDefs.forEach(([key, label]) => {
        if (!detail.stems || !detail.stems[key]) return;
        const a = document.createElement("a");
        a.className = "btn-secondary";
        a.href = detail.stems[key];
        a.download = `${detail.id}-${key}.mp3`;
        a.textContent = `${label.replace(/^[^\s]+\s/, "")} (.mp3) ↓`;
        ex.appendChild(a);
      });
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function playLyricsStem(detail, stemKey, startSeconds = null) {
    const url = detail.stems && detail.stems[stemKey];
    if (!url) return;
    const trackId = `lyrics:${detail.id}:${stemKey}`;
    const stemNames = { source: "Original Audio", lead: "Lead Vocal Stem", backing: "Backing Vocal Stem", vocals: "All Vocals" };
    if (!state.currentTrack || state.currentTrack.id !== trackId) {
      playTrack({
        id: trackId,
        title: `${detail.title} (${stemNames[stemKey] || stemKey})`,
        subtitle: `Lyrics Transcript · ${(detail.language_detected || "").toUpperCase()}`,
        audio_url: url,
        download_name: `${detail.id}-${stemKey}.mp3`,
      }).then(() => {
        if (startSeconds !== null && startSeconds >= 0) audioEl.currentTime = startSeconds;
      });
    } else {
      if (startSeconds !== null && startSeconds >= 0) audioEl.currentTime = startSeconds;
      if (audioEl.paused) audioEl.play().catch(() => {});
    }
  }

  function seekLyricsAudio(detail, seconds) {
    const stemKey = (detail.stems && detail.stems[state.lyricsActiveStem]) ? state.lyricsActiveStem : "source";
    playLyricsStem(detail, stemKey, seconds);
  }

  function loadLyricsIntoComposer() {
    const d = state.selectedLyrics;
    if (!d) return;
    applyPreset({
      name: d.title,
      title: d.title,
      style: "expressive studio vocal, layered backing harmonies",
      lyrics: d.lyrics_marked || d.lyrics_plain || "",
      cot: "melody",
      ode_steps: 8,
      precision: "8bit",
    });
    switchTab("create");
    toast("Loaded transcribed lyrics into Create tab!", "ok");
  }

  // --- Detail Modal ---
  async function openAlbumTrackModal(track, preferredVerKey = null) {
    try {
      const detail = await api(track.detail_url);
      const hasAudio = detail.has_audio !== false;
      const versions = detail.versions || {};
      let currentVerKey =
        (preferredVerKey && versions[preferredVerKey] && preferredVerKey) ||
        detail.active_version ||
        Object.keys(versions)[0] ||
        null;

      const applyModalVersion = (vkey) => {
        currentVerKey = vkey;
        const ver = (vkey && versions[vkey]) || null;
        const effAbc = ver && ver.abc !== undefined ? ver.abc : detail.abc;
        const effSeconds = ver ? ver.audio_seconds : detail.audio_seconds;
        const effFormat = ver ? ver.format : detail.format;
        const effSize = ver ? ver.file_size_mb : detail.file_size_mb;
        const effGenAt = (ver && ver.generated_at) || detail.generated_at || detail.created_at;
        const effAudioUrl = ver ? ver.audio_url : detail.audio_url;
        const effTrackId = ver ? ver.track_id : detail.track_id;

        state.modalSong = {
          ...detail,
          abc: effAbc,
          active_version: vkey,
          cot: detail.cot || "melody",
          precision: state.models && state.models.backend === "torch" ? "bf16" : "8bit",
        };

        const verSuffix =
          vkey === "mac" || vkey === "win" ? ` [${platformLabel(vkey)}]` : "";
        $("modalTitle").textContent = `${detail.title}${verSuffix}`;
        $("modalStyle").textContent = detail.style || "(No style prompt file)";
        $("modalLyrics").textContent = detail.lyrics || (detail.instrumental ? "(Instrumental)" : "(No lyrics file)");

        const conceptParts = [];
        if (detail.concept && detail.concept.trim()) conceptParts.push(detail.concept.trim());
        if (detail.wordplay && detail.wordplay.trim()) conceptParts.push(`Science & Wordplay:\n${detail.wordplay.trim()}`);
        const fullConcept = conceptParts.join("\n\n");
        const hasConcept = Boolean(fullConcept);
        $("modalConceptSection").classList.toggle("hidden", !hasConcept);
        if (hasConcept) $("modalConcept").textContent = fullConcept;

        const effTruncated = Boolean(ver ? ver.truncated : detail.truncated);
        $("modalBadges").innerHTML = `
          ${
            hasAudio
              ? `<span class="badge badge-accent mono">${fmtTime(effSeconds)}</span>`
              : '<span class="badge badge-draft">Prompt Ready</span>'
          }
          ${
            hasAudio && effTruncated
              ? '<span class="badge badge-truncated" title="Hit max_tokens ceiling before song ending — load into Create (9000 tok) to render full ending">⚠ Truncated</span>'
              : ""
          }
          ${vkey === "mac" || vkey === "win" ? `<span class="badge badge-platform plat-${vkey} mono">${platformIcon(vkey)} _${vkey}</span>` : ""}
          <span class="badge">${detail.album_title}</span>
          <span class="badge">${detail.artist}</span>
          ${detail.language ? `<span class="badge">${detail.language}</span>` : ""}
          ${detail.bpm ? `<span class="badge mono">${detail.bpm}</span>` : ""}
          ${detail.key ? `<span class="badge mono">${detail.key}</span>` : ""}
          <span class="badge mono">${hasAudio ? effFormat : `${detail.ode_steps || 32} steps · ${detail.max_tokens || 9000} tok`}</span>
        `;

        const hasAbc = Boolean(effAbc && effAbc.trim());
        $("modalAbcSection").classList.toggle("hidden", !hasAbc);
        if (hasAbc) $("modalAbc").textContent = effAbc;

        $("modalStatsLabel").textContent = "Track Metadata";
        $("modalStats").innerHTML = hasAudio
          ? `
          <div class="stat-item"><span>Album</span></div>
          <div class="stat-item"><span>File / Version</span></div>
          <div class="stat-item"><span>Generated</span>${fmtTimestamp(effGenAt, true)}</div>
          <div class="stat-item"><span>Duration / Format</span>${fmtTime(effSeconds)} · ${effFormat} (${effSize} MB)</div>
        `
          : `
          <div class="stat-item"><span>Album</span></div>
          <div class="stat-item"><span>Artist</span></div>
          <div class="stat-item"><span>Languages</span></div>
          <div class="stat-item"><span>Studio Settings</span>${detail.ode_steps || 32} steps · ${detail.max_tokens || 5000} tokens</div>
        `;
        const statItems = $("modalStats").querySelectorAll(".stat-item");
        statItems[0].append(document.createTextNode(detail.album_title || "—"));
        if (hasAudio) {
          statItems[1].append(document.createTextNode(effTrackId || "—"));
        } else {
          statItems[1].append(document.createTextNode(detail.artist || "—"));
          if (statItems[2]) statItems[2].append(document.createTextNode(detail.language || "—"));
        }

        const verSection = $("modalVersionSection");
        const verBar = $("modalVersionBar");
        const counterpartAct = getCounterpartAction(detail);
        const showVerBar =
          hasAudio && Boolean(versions.mac || versions.win || versions.linux || Object.keys(versions).length > 1);
        verSection.classList.toggle("hidden", !showVerBar);
        if (showVerBar) {
          verBar.innerHTML = "";
          ["mac", "win", "linux", "default"].forEach((k) => {
            const v = versions[k];
            if (!v) return;
            const b = document.createElement("button");
            b.type = "button";
            b.className = `ver-pill ver-${k === "linux" ? "default" : k}` + (k === vkey ? " active" : "");
            b.textContent = `▶ Listen ${platformIcon(k)} ${platformLabel(k)} (${fmtTime(v.audio_seconds)} · ${v.format})`;
            b.addEventListener("click", () => {
              applyModalVersion(k);
              state.selectedTrackVersion[trackGroupKey(detail)] = k;
              const qItem = toQueueItemFromAlbumTrack(detail, k);
              playFromQueue([qItem], 0);
            });
            verBar.appendChild(b);
          });

          if (counterpartAct) {
            const cpPill = document.createElement("button");
            cpPill.type = "button";
            cpPill.disabled = !counterpartAct.enabled;
            cpPill.className =
              "ver-pill " +
              (counterpartAct.enabled ? "ver-counterpart-active" : "ver-counterpart-disabled");
            cpPill.textContent = counterpartAct.label;
            cpPill.title = counterpartAct.tooltip;
            if (counterpartAct.enabled) {
              cpPill.addEventListener("click", () =>
                triggerCounterpartGeneration(
                  detail.album_id,
                  counterpartAct.sourceVer.track_id,
                  detail.collection || "albums"
                )
              );
            }
            verBar.appendChild(cpPill);
          }
        }

        const cpFooterBtn = $("modalCounterpartBtn");
        if (cpFooterBtn) {
          if (counterpartAct) {
            cpFooterBtn.classList.remove("hidden");
            cpFooterBtn.disabled = !counterpartAct.enabled;
            cpFooterBtn.textContent = counterpartAct.label;
            cpFooterBtn.title = counterpartAct.tooltip;
            cpFooterBtn.onclick = counterpartAct.enabled
              ? () =>
                  triggerCounterpartGeneration(
                    detail.album_id,
                    counterpartAct.sourceVer.track_id,
                    detail.collection || "albums"
                  )
              : null;
          } else {
            cpFooterBtn.classList.add("hidden");
            cpFooterBtn.onclick = null;
          }
        }

        const dlEl = $("modalDownloadLink");
        const remixEl = $("modalRemixBtn");
        const hostPlat = getHostPlatformTag();
        const modalLoadNoun = detail.instrumental ? "Prompt" : "Lyrics";
        const isRelModal = detail.collection === "releases";
        if (hasAudio) {
          dlEl.classList.remove("hidden");
          dlEl.href = isRelModal ? releaseDownloadUrl(detail, ver) : effAudioUrl;
          dlEl.download = isRelModal ? releaseFileBase(detail) : `${detail.album_id}-${effTrackId}`;
          dlEl.textContent = `Download ${vkey === "mac" || vkey === "win" ? platformLabel(vkey) + " " : ""}${effFormat}`;
          remixEl.className = "btn-secondary";
          remixEl.textContent = `✦ Load ${modalLoadNoun} into Create (→ _${hostPlat})`;
        } else {
          dlEl.classList.add("hidden");
          remixEl.className = "btn-primary btn-compact";
          remixEl.textContent = `✦ Load ${modalLoadNoun} into Create (→ _${hostPlat})`;
        }
      };

      applyModalVersion(currentVerKey);
      const modalStateSel = $("modalStateSelect");
      const modalNotesIn = $("modalNotesInput");
      if (modalStateSel && modalNotesIn) {
        const curState = detail.review_state || "";
        modalStateSel.value = curState;
        modalStateSel.className = `state-select ${getReviewStateMeta(curState).cls}`;
        modalNotesIn.value = detail.review_notes || "";
      }
      const isRel = detail.collection === "releases";
      if ($("modalMoveExamplesBtn")) {
        $("modalMoveExamplesBtn").classList.toggle("hidden", isRel || detail.album_id === "examples");
      }
      if ($("modalWipeTrackBtn")) {
        $("modalWipeTrackBtn").classList.toggle("hidden", isRel || !hasAudio);
      }
      if ($("modalGenerateDraftBtn")) {
        const showDraftGen = !isRel && !hasAudio;
        $("modalGenerateDraftBtn").classList.toggle("hidden", !showDraftGen);
        if (showDraftGen) {
          const hostPlat = getHostPlatformTag();
          const gpuBusy = Boolean(
            (state.job && state.job.status === "running") ||
              (state.analysisJob && state.analysisJob.status === "running")
          );
          const modelsReady = Boolean(state.models && state.models.ready);
          $("modalGenerateDraftBtn").disabled = gpuBusy || !modelsReady;
          $("modalGenerateDraftBtn").textContent = `⚡ ${platformIcon(hostPlat)} Generate (_${hostPlat})`;
        }
      }
      if ($("modalDeleteTrackBtn")) {
        $("modalDeleteTrackBtn").classList.toggle("hidden", isRel);
      }
      $("detailModal").classList.remove("hidden");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // --- Persistent Waveform Audio Player & Auto-Play Queue ---
  const audioEl = $("audioEl");

  function renderPlayerVersionSwitch() {
    const wrap = $("playerVersionSwitch");
    if (!wrap) return;
    const ct = state.currentTrack;
    const versions = (ct && ct.versions) || {};
    const avail = ["mac", "win", "linux", "default"].filter((k) => versions[k]);
    if (!ct || avail.length < 2) {
      wrap.classList.add("hidden");
      wrap.innerHTML = "";
      return;
    }
    wrap.classList.remove("hidden");
    wrap.innerHTML = "";
    avail.forEach((k) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ver-seg-btn" + (ct.versionKey === k ? " active" : "");
      btn.textContent = `${platformIcon(k)} ${platformLabel(k)}`;
      btn.title = `Switch playback to ${platformLabel(k)} version (${versions[k].track_id})`;
      btn.addEventListener("click", () => switchCurrentTrackVersion(k));
      wrap.appendChild(btn);
    });
  }

  function switchCurrentTrackVersion(verKey) {
    const ct = state.currentTrack;
    if (!ct || !ct.rawTrack || !ct.versions || !ct.versions[verKey]) return;
    if (ct.versionKey === verKey) return;
    if (ct.groupKey) state.selectedTrackVersion[ct.groupKey] = verKey;
    const nextItem = toQueueItemFromAlbumTrack(ct.rawTrack, verKey);
    if (state.playQueueIndex >= 0 && state.playQueueIndex < state.playQueue.length) {
      state.playQueue[state.playQueueIndex] = nextItem;
    }
    playTrack(nextItem, { keepQueue: true });
  }

  function syncPlayerQueueUI() {
    const autoBtn = $("playerAutoNextBtn");
    if (autoBtn) {
      autoBtn.classList.toggle("active", state.autoPlayNext);
      autoBtn.textContent = state.autoPlayNext ? "Auto-Next: ON" : "Auto-Next: OFF";
    }

    const prevBtn = $("playerPrevBtn");
    const nextBtn = $("playerNextBtn");
    const hasQueue = state.playQueue.length > 1 || (state.playQueue.length === 1 && state.loopMode === "album");
    if (prevBtn) prevBtn.disabled = !state.currentTrack;
    if (nextBtn) nextBtn.disabled = !hasQueue;

    const loopBtn = $("playerLoopBtn");
    if (loopBtn) {
      const mode = state.loopMode || "off";
      loopBtn.classList.toggle("loop-album", mode === "album");
      loopBtn.classList.toggle("loop-track", mode === "track");
      loopBtn.textContent = mode === "album" ? "🔁 Loop: Album" : mode === "track" ? "🔂 Loop: Track" : "↻ Loop: Off";
      loopBtn.title = "Cycle loop mode: Off → Album (whole queue) → Track";
    }

    renderPlayerVersionSwitch();

    if (state.currentTrack) {
      let sub = state.currentTrack.baseSubtitle || state.currentTrack.subtitle || "";
      const continuing = (state.autoPlayNext || state.loopMode === "album") && state.loopMode !== "track";
      if (continuing && state.playQueueIndex >= 0 && state.playQueue.length > 1) {
        const nextIdx = state.playQueueIndex + 1;
        if (nextIdx < state.playQueue.length) {
          sub = `${sub} · Next: ${state.playQueue[nextIdx].title}`;
        } else if (state.loopMode === "album") {
          sub = `${sub} · Next (loop): ${state.playQueue[0].title}`;
        }
      }
      $("playerSubtitle").textContent = sub;
    }
  }

  function updateMediaSession(track) {
    if (!("mediaSession" in navigator) || !track) return;
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: track.title || "YuE2 Track",
        artist: track.artist || "YuE2 Studio",
        album: track.album_title || "Albums",
      });
      navigator.mediaSession.setActionHandler("play", () => audioEl.play().catch(() => {}));
      navigator.mediaSession.setActionHandler("pause", () => audioEl.pause());
      navigator.mediaSession.setActionHandler("previoustrack", () => playPrevTrack());
      navigator.mediaSession.setActionHandler("nexttrack", () => playNextTrack(true));
    } catch (_) {}
  }

  function playFromQueue(queue, index) {
    if (!Array.isArray(queue) || index < 0 || index >= queue.length) return Promise.resolve();
    state.playQueue = queue;
    state.playQueueIndex = index;
    return playTrack(queue[index], { keepQueue: true });
  }

  function playNextTrack(manual = false) {
    if (!state.playQueue.length) return;
    const nextIdx = state.playQueueIndex + 1;
    if (nextIdx < state.playQueue.length) {
      playFromQueue(state.playQueue, nextIdx);
    } else if (manual || state.loopMode === "album") {
      playFromQueue(state.playQueue, 0);
    }
  }

  function playPrevTrack() {
    if (!state.currentTrack) return;
    if (audioEl.currentTime > 3.5 || state.playQueue.length <= 1) {
      audioEl.currentTime = 0;
      if (audioEl.paused) audioEl.play().catch(() => {});
      return;
    }
    const prevIdx = (state.playQueueIndex - 1 + state.playQueue.length) % state.playQueue.length;
    playFromQueue(state.playQueue, prevIdx);
  }

  async function playTrack(track, opts = {}) {
    if (!opts.keepQueue) {
      state.playQueue = [track];
      state.playQueueIndex = 0;
    }
    state.currentTrack = track;
    state.waveformPeaks = null;
    $("playerBar").classList.remove("hidden");
    $("playerTitle").textContent = track.title;
    $("playerDownloadLink").href = track.audio_url;
    $("playerDownloadLink").download = track.download_name;
    syncPlayerQueueUI();
    updateMediaSession(track);

    audioEl.src = track.audio_url;
    audioEl.volume = Number($("playerVolume").value);
    try {
      await audioEl.play();
    } catch (_) {}
    renderAlbumList();
    if (state.activeTab === "release") renderReleaseView();
    requestAnimationFrame(() => {
      const viewId = state.activeTab === "release" ? "releaseView" : state.activeTab === "albums" ? "albumsView" : null;
      const activeCard = viewId ? document.querySelector(`#${viewId} .song-card.playing`) : null;
      if (activeCard) {
        activeCard.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    });
    drawWaveform();
    decodeWaveform(track.audio_url);
  }

  function togglePlayPause() {
    if (!state.currentTrack) return;
    if (audioEl.paused) audioEl.play().catch(() => {});
    else audioEl.pause();
  }

  let _waveformAbortCtrl = null;

  function _fallbackWaveformPeaks() {
    const bars = 120;
    const peaks = new Float32Array(bars);
    for (let i = 0; i < bars; i++) {
      peaks[i] = 0.25 + 0.65 * Math.abs(Math.sin(i * 0.28) * Math.cos(i * 0.11));
    }
    return peaks;
  }

  async function decodeWaveform(url) {
    if (_waveformAbortCtrl) {
      try { _waveformAbortCtrl.abort(); } catch (_) {}
      _waveformAbortCtrl = null;
    }
    const isMobileOrCompact = window.matchMedia && window.matchMedia("(max-width: 900px)").matches;
    const isLosslessFlac = /\/flac(\?|$)|\.flac(\?|$)/i.test(String(url || ""));
    if (isMobileOrCompact || isLosslessFlac) {
      state.waveformPeaks = _fallbackWaveformPeaks();
      drawWaveform();
      return;
    }
    const ctrl = new AbortController();
    _waveformAbortCtrl = ctrl;
    try {
      const resp = await fetch(url, { signal: ctrl.signal });
      const buf = await resp.arrayBuffer();
      if (ctrl.signal.aborted) return;
      if (!state.audioCtx) {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        state.audioCtx = new AudioCtx();
      }
      const decoded = await state.audioCtx.decodeAudioData(buf);
      if (ctrl.signal.aborted) return;
      const ch = decoded.getChannelData(0);
      const bars = 120;
      const block = Math.max(1, Math.floor(ch.length / bars));
      const peaks = new Float32Array(bars);
      let maxVal = 0.001;
      for (let i = 0; i < bars; i++) {
        let sum = 0;
        const start = i * block;
        const end = Math.min(ch.length, start + block);
        for (let j = start; j < end; j += 4) {
          const v = Math.abs(ch[j]);
          if (v > sum) sum = v;
        }
        peaks[i] = sum;
        if (sum > maxVal) maxVal = sum;
      }
      for (let i = 0; i < bars; i++) peaks[i] /= maxVal;
      state.waveformPeaks = peaks;
      drawWaveform();
    } catch (_) {
      if (ctrl.signal.aborted) return;
      state.waveformPeaks = _fallbackWaveformPeaks();
      drawWaveform();
    }
  }

  function drawWaveform() {
    const canvas = $("waveformCanvas");
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const width = Math.max(200, Math.floor(rect.width));
    const height = 44;
    if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
      canvas.width = width * dpr;
      canvas.height = height * dpr;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const peaks = state.waveformPeaks || Float32Array.from({ length: 100 }, (_, i) => 0.18 + 0.25 * Math.abs(Math.sin(i * 0.3)));
    const progress = audioEl.duration ? audioEl.currentTime / audioEl.duration : 0;
    const barCount = peaks.length;
    const gap = 2;
    const barWidth = Math.max(2, (width - gap * (barCount - 1)) / barCount);

    for (let i = 0; i < barCount; i++) {
      const x = i * (barWidth + gap);
      const h = Math.max(4, peaks[i] * (height - 6));
      const y = (height - h) / 2;
      const played = i / barCount <= progress;
      ctx.fillStyle = played ? "#f59e0b" : "rgba(255, 255, 255, 0.22)";
      ctx.beginPath();
      ctx.roundRect(x, y, barWidth, h, 2);
      ctx.fill();
    }
  }

  // --- SSE Real-Time Stream ---
  function connectEvents() {
    const es = new EventSource("/api/events");
    es.addEventListener("system", (e) => renderSystem(JSON.parse(e.data)));
    es.addEventListener("models", (e) => renderModels(JSON.parse(e.data)));
    es.addEventListener("job", (e) => {
      const prevStatus = state.job && state.job.status;
      const next = JSON.parse(e.data);
      renderJob(next);
      if (prevStatus === "running" && next.status === "completed") {
        toast(`"${next.title}" is ready to play!`, "ok");
      } else if (prevStatus === "running" && next.status === "failed") {
        toast(`Generation failed: ${next.error || "Unknown error"}`, "error");
      }
    });
    es.addEventListener("analysis_job", (e) => {
      const prev = state.analysisJob && state.analysisJob.status;
      const next = JSON.parse(e.data);
      renderAnalysisJob(next);
      if (prev === "running" && next.status === "completed") {
        toast(`Analysis complete for "${next.title}"!`, "ok");
      } else if (prev === "running" && next.status === "failed") {
        toast(`Analysis failed: ${next.error || "Unknown error"}`, "error");
      }
    });
    es.addEventListener("lyrics_job", (e) => {
      const prev = state.lyricsJob && state.lyricsJob.status;
      const next = JSON.parse(e.data);
      renderLyricsJob(next);
      if (prev === "running" && next.status === "completed") {
        toast(`Lyrics transcription complete for "${next.title}"!`, "ok");
      } else if (prev === "running" && next.status === "error") {
        toast(`Transcription failed: ${next.error || "Unknown error"}`, "error");
      }
    });
    es.addEventListener("songs_updated", async (e) => {
      const payload = JSON.parse(e.data);
      await Promise.all([refreshAlbums(), refreshReleases()]);
      if (payload.song_id) {
        const isMidBatch = Boolean(payload.batch_active || (payload.batch_total && payload.batch_total > 1));
        const playerIdle = !state.currentTrack || audioEl.paused;
        if (!isMidBatch || (playerIdle && payload.batch_completed === 1)) {
          playGeneratedSongById(payload.song_id, payload.album_id || null, payload.album_track_id || null);
        }
      }
    });
    es.addEventListener("analyses_updated", (e) => {
      const payload = JSON.parse(e.data);
      refreshAnalyses(payload.analysis_id || null);
    });
    es.addEventListener("lyrics_updated", (e) => {
      const payload = JSON.parse(e.data);
      refreshLyrics(payload.transcript_id || null);
    });
    es.addEventListener("albums_updated", () => {
      refreshAlbums();
    });
    es.addEventListener("releases_updated", () => {
      refreshReleases();
    });
    es.onerror = () => {
      es.close();
      setTimeout(connectEvents, 3000);
    };
  }

  // --- Wire Events ---
  $("tabCreate").addEventListener("click", () => switchTab("create"));
  if ($("tabAlbums")) $("tabAlbums").addEventListener("click", () => switchTab("albums"));
  if ($("tabRelease")) $("tabRelease").addEventListener("click", () => switchTab("release"));
  $("tabAnalyze").addEventListener("click", () => switchTab("analyze"));
  if ($("tabLyrics")) $("tabLyrics").addEventListener("click", () => switchTab("lyrics"));

  $("generateForm").addEventListener("submit", submitGenerate);
  $("downloadModelBtn").addEventListener("click", triggerDownload);
  $("topDownloadBtn").addEventListener("click", triggerDownload);
  $("cancelJobBtn").addEventListener("click", async () => {
    try {
      const isBatchActive = Boolean(state.job && state.job.batch && state.job.batch.active);
      await api("/api/jobs/cancel", { method: "POST" });
      toast(isBatchActive ? "Stopping batch queue..." : "Cancelling generation...", "info");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  if ($("skipJobBtn")) {
    $("skipJobBtn").addEventListener("click", async () => {
      try {
        await api("/api/jobs/skip", { method: "POST" });
        toast("Skipping current track and advancing to next in queue...", "info");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }
  if ($("generateAllMissingBtn")) {
    $("generateAllMissingBtn").addEventListener("click", () => {
      const scopeAlbum =
        state.selectedAlbumId && state.selectedAlbumId !== "all" ? state.selectedAlbumId : null;
      triggerBatchGenerateMissing(scopeAlbum);
    });
  }

  // Analysis Upload & Controls
  const dropZone = $("dropZone");
  const fileInput = $("audioFileInput");
  dropZone.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", (e) => {
    if (e.target.files && e.target.files[0]) setSelectedFile(e.target.files[0]);
  });
  dropZone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropZone.classList.add("dragover");
  });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragover"));
  dropZone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropZone.classList.remove("dragover");
    if (e.dataTransfer.files && e.dataTransfer.files[0]) setSelectedFile(e.dataTransfer.files[0]);
  });

  $("analyzeForm").addEventListener("submit", submitAnalyze);
  if ($("convertMp3Btn")) {
    $("convertMp3Btn").addEventListener("click", convertSelectedFileToMp3);
  }
  $("cancelAnalysisBtn").addEventListener("click", async () => {
    try {
      await api("/api/analyses/cancel", { method: "POST" });
      toast("Cancelling analysis...", "info");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("resPlayBtn").addEventListener("click", () => {
    const d = state.selectedAnalysis;
    if (!d || !d.audio_url) return;
    const tid = `analysis:${d.id}`;
    if (state.currentTrack && state.currentTrack.id === tid) togglePlayPause();
    else {
      playTrack({
        id: tid,
        title: d.title,
        subtitle: `Analyzed Audio · ${d.bpm || "--"} BPM · Key ${d.key || "--"}`,
        audio_url: d.audio_url,
        download_name: d.download_filename || d.source_filename || `${d.id}.audio`,
      });
    }
  });
  $("resCoverBtn").addEventListener("click", loadAnalysisIntoCoverComposer);
  $("copyResAbcBtn").addEventListener("click", async () => {
    if (state.selectedAnalysis && state.selectedAnalysis.abc) {
      await navigator.clipboard.writeText(state.selectedAnalysis.abc);
      toast("Copied extracted ABC score to clipboard", "ok");
    }
  });

  $("styleInput").addEventListener("input", highlightActiveChips);
  $("songTitle").addEventListener("input", updateOutputPreview);
  if ($("targetAlbumSelect")) $("targetAlbumSelect").addEventListener("change", updateOutputPreview);
  if ($("targetStemInput")) $("targetStemInput").addEventListener("input", updateOutputPreview);
  document
    .querySelectorAll("#platformPrefGroup .ver-seg-btn, #releasePlatformPrefGroup .ver-seg-btn")
    .forEach((btn) => {
      btn.addEventListener("click", () => {
        state.preferredPlatform = btn.dataset.plat || "auto";
        localStorage.setItem("yue2_preferred_platform", state.preferredPlatform);
        // Clear per-card manual overrides when switching global preference so all cards follow the preference
        state.selectedTrackVersion = {};
        syncPlatformPrefButtons();
        renderAlbumList();
        renderReleaseView();
      });
    });
  $("clearStyleBtn").addEventListener("click", () => {
    $("styleInput").value = "";
    highlightActiveChips();
  });
  $("clearAbcBtn").addEventListener("click", () => {
    $("abcInput").value = "";
    toast("Cleared custom ABC score", "info");
  });

  document.querySelectorAll(".chip-insert").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ta = $("lyricsInput");
      const sec = btn.dataset.section;
      const start = ta.selectionStart ?? ta.value.length;
      const prefix = start > 0 && !ta.value.slice(0, start).endsWith("\n\n") ? "\n\n" : "";
      const insert = `${prefix}${sec}\n`;
      ta.value = ta.value.slice(0, start) + insert + ta.value.slice(ta.selectionEnd ?? start);
      ta.focus();
      ta.selectionStart = ta.selectionEnd = start + insert.length;
    });
  });

  $("randomSeedBtn").addEventListener("click", () => {
    $("seedInput").value = String(Math.floor(Math.random() * 2_000_000_000));
  });
  $("tempInput").addEventListener("input", (e) => ($("tempVal").textContent = e.target.value));
  $("topPInput").addEventListener("input", (e) => ($("topPVal").textContent = e.target.value));
  $("repInput").addEventListener("input", (e) => ($("repVal").textContent = e.target.value));
  $("searchLibrary").addEventListener("input", renderAlbumList);
  if ($("filterReviewState")) {
    $("filterReviewState").addEventListener("change", (e) => {
      state.selectedStateFilter = e.target.value || "all";
      renderAlbumList();
    });
  }
  $("toggleAllAlbumsBtn").addEventListener("click", () => {
    const allCollapsed = state.albums.length > 0 && state.albums.every((a) => state.collapsedAlbums.has(a.id));
    if (allCollapsed) {
      state.collapsedAlbums.clear();
    } else {
      state.albums.forEach((a) => state.collapsedAlbums.add(a.id));
    }
    syncCollapseAllBtn();
    renderAlbumList();
  });
  $("refreshAlbumsBtn").addEventListener("click", async () => {
    await refreshAlbums();
    toast("Refreshed albums list", "info");
  });
  if ($("searchRelease")) {
    $("searchRelease").addEventListener("input", renderReleaseView);
  }
  if ($("filterReleaseTier")) {
    $("filterReleaseTier").addEventListener("change", (e) => {
      state.selectedReleaseTier = e.target.value || "all";
      renderReleaseView();
    });
  }
  if ($("filterReleaseLang")) {
    $("filterReleaseLang").addEventListener("change", (e) => {
      state.selectedReleaseLang = e.target.value || "all";
      renderReleaseView();
    });
  }
  if ($("refreshReleasesBtn")) {
    $("refreshReleasesBtn").addEventListener("click", async () => {
      await refreshReleases();
      toast("Refreshed releases", "info");
    });
  }

  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && state.activeTab === "create") {
      submitGenerate();
    }
  });

  // Audio player events
  $("playerPlayBtn").addEventListener("click", togglePlayPause);
  $("playerPrevBtn").addEventListener("click", () => playPrevTrack());
  $("playerNextBtn").addEventListener("click", () => playNextTrack(true));
  $("playerAutoNextBtn").addEventListener("click", () => {
    state.autoPlayNext = !state.autoPlayNext;
    localStorage.setItem("yue2_auto_play_next", state.autoPlayNext ? "1" : "0");
    if (state.autoPlayNext && state.loopMode === "track") {
      setLoopMode("off");
    }
    syncPlayerQueueUI();
  });
  audioEl.addEventListener("play", () => {
    $("playerPlayBtn").textContent = "❚❚";
    renderAlbumList();
    if (state.activeTab === "release") renderReleaseView();
  });
  audioEl.addEventListener("pause", () => {
    $("playerPlayBtn").textContent = "▶";
    renderAlbumList();
    if (state.activeTab === "release") renderReleaseView();
  });
  audioEl.addEventListener("ended", () => {
    if (audioEl.loop || state.loopMode === "track") return;
    if (state.playQueue.length > 0 && (state.autoPlayNext || state.loopMode === "album")) {
      const nextIdx = state.playQueueIndex + 1;
      if (nextIdx < state.playQueue.length) {
        playFromQueue(state.playQueue, nextIdx);
        return;
      }
      if (state.loopMode === "album") {
        playFromQueue(state.playQueue, 0);
        return;
      }
    }
    $("playerPlayBtn").textContent = "▶";
    renderAlbumList();
    if (state.activeTab === "release") renderReleaseView();
  });
  audioEl.addEventListener("loadedmetadata", () => {
    $("playerDuration").textContent = fmtTime(audioEl.duration);
    drawWaveform();
  });
  audioEl.addEventListener("timeupdate", () => {
    $("playerCurrentTime").textContent = fmtTime(audioEl.currentTime);
    drawWaveform();
  });
  $("playerVolume").addEventListener("input", (e) => {
    audioEl.volume = Number(e.target.value);
  });
  $("playerLoopBtn").addEventListener("click", cycleLoopMode);
  $("waveformContainer").addEventListener("click", (e) => {
    if (!audioEl.duration) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const frac = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    audioEl.currentTime = frac * audioEl.duration;
    drawWaveform();
  });
  window.addEventListener("resize", drawWaveform);

  // Modal events
  $("modalCloseBtn").addEventListener("click", () => $("detailModal").classList.add("hidden"));
  $("detailModal").addEventListener("click", (e) => {
    if (e.target === $("detailModal")) $("detailModal").classList.add("hidden");
  });
  $("copyAbcBtn").addEventListener("click", async () => {
    if (state.modalSong && state.modalSong.abc) {
      await copyText(state.modalSong.abc, "ABC score");
    }
  });
  if ($("copyDkLyricsBtn")) {
    $("copyDkLyricsBtn").addEventListener("click", () => {
      if (!state.modalSong) return;
      const plain =
        state.modalSong.distrokid_lyrics ||
        String(state.modalSong.lyrics || "")
          .replace(/^\s*\[[^\]]+\]\s*$/gm, "")
          .replace(/\n{3,}/g, "\n\n")
          .trim();
      copyText(plain, "DistroKid plain lyrics");
    });
  }
  if ($("copyRawLyricsBtn")) {
    $("copyRawLyricsBtn").addEventListener("click", () => {
      if (!state.modalSong) return;
      copyText(state.modalSong.lyrics || "", "Studio lyrics");
    });
  }
  $("modalRemixBtn").addEventListener("click", () => {
    if (!state.modalSong) return;
    const s = state.modalSong;
    $("detailModal").classList.add("hidden");
    loadAlbumTrackIntoStudio(s, false);
  });
  if ($("modalMoveExamplesBtn")) {
    $("modalMoveExamplesBtn").addEventListener("click", () => {
      if (!state.modalSong) return;
      const s = state.modalSong;
      const rKey = s.review_key || s.txt_stem || s.track_id;
      moveSongToTarget(s.album_id, rKey, "examples", s.title);
    });
  }
  if ($("modalWipeTrackBtn")) {
    $("modalWipeTrackBtn").addEventListener("click", () => {
      if (!state.modalSong) return;
      const s = state.modalSong;
      const rKey = s.review_key || s.txt_stem || s.track_id;
      wipeSongInAlbum(s.album_id, rKey, s.title);
    });
  }
  if ($("modalGenerateDraftBtn")) {
    $("modalGenerateDraftBtn").addEventListener("click", () => {
      if (!state.modalSong) return;
      const s = state.modalSong;
      const rKey = s.review_key || s.txt_stem || s.track_id;
      triggerSingleDraftGeneration(s.album_id, rKey, s.title);
    });
  }
  if ($("modalDeleteTrackBtn")) {
    $("modalDeleteTrackBtn").addEventListener("click", () => {
      if (!state.modalSong) return;
      const s = state.modalSong;
      const rKey = s.review_key || s.txt_stem || s.track_id;
      removeSongFromAlbum(s.album_id, rKey, s.title);
    });
  }
  if ($("modalStateSelect")) {
    $("modalStateSelect").addEventListener("change", async (e) => {
      if (!state.modalSong) return;
      const s = state.modalSong;
      const val = e.target.value;
      $("modalStateSelect").className = `state-select ${getReviewStateMeta(val).cls}`;
      const rKey = s.review_key || s.txt_stem || s.track_id;
      await saveTrackReview(s.album_id, rKey, { state: val }, s.title, s.collection || "albums");
    });
  }
  if ($("modalSaveNotesBtn") && $("modalNotesInput")) {
    const submitModalNotes = async () => {
      if (!state.modalSong) return;
      const s = state.modalSong;
      const rKey = s.review_key || s.txt_stem || s.track_id;
      await saveTrackReview(
        s.album_id,
        rKey,
        { notes: $("modalNotesInput").value },
        s.title,
        s.collection || "albums"
      );
    };
    $("modalSaveNotesBtn").addEventListener("click", submitModalNotes);
    $("modalNotesInput").addEventListener("keydown", (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
        ev.preventDefault();
        submitModalNotes();
      }
    });
  }

  // Lyrics Upload & Controls
  const lyricsDropZone = $("lyricsDropZone");
  const lyricsFileInput = $("lyricsFileInput");
  if (lyricsDropZone && lyricsFileInput) {
    lyricsDropZone.addEventListener("click", () => lyricsFileInput.click());
    lyricsFileInput.addEventListener("change", (e) => {
      if (e.target.files && e.target.files[0]) setSelectedLyricsFile(e.target.files[0]);
    });
    lyricsDropZone.addEventListener("dragover", (e) => {
      e.preventDefault();
      lyricsDropZone.classList.add("drag-over");
    });
    lyricsDropZone.addEventListener("dragleave", () => lyricsDropZone.classList.remove("drag-over"));
    lyricsDropZone.addEventListener("drop", (e) => {
      e.preventDefault();
      lyricsDropZone.classList.remove("drag-over");
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
        setSelectedLyricsFile(e.dataTransfer.files[0]);
      }
    });
  }
  if ($("lyricsForm")) $("lyricsForm").addEventListener("submit", submitLyricsUpload);
  if ($("cancelLyricsBtn")) {
    $("cancelLyricsBtn").addEventListener("click", async () => {
      try {
        await api("/api/lyrics/cancel", { method: "POST" });
        toast("Cancelling transcription...", "info");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }
  if ($("lyricsFilterGroup")) {
    $("lyricsFilterGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-filter]");
      if (!btn) return;
      state.lyricsFilter = btn.dataset.filter || "all";
      $("lyricsFilterGroup").querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
      renderLyricsTimeline();
    });
  }
  if ($("copyMarkedLyricsBtn")) {
    $("copyMarkedLyricsBtn").addEventListener("click", async () => {
      if (!state.selectedLyrics) return;
      await copyText(state.selectedLyrics.lyrics_marked || "", "Marked lyrics copied!");
    });
  }
  if ($("copyPlainLyricsBtn")) {
    $("copyPlainLyricsBtn").addEventListener("click", async () => {
      if (!state.selectedLyrics) return;
      await copyText(state.selectedLyrics.lyrics_plain || "", "Plain lyrics copied!");
    });
  }
  if ($("lyricsLoadComposerBtn")) {
    $("lyricsLoadComposerBtn").addEventListener("click", loadLyricsIntoComposer);
  }

  // --- Bootstrap ---
  async function init() {
    const initialHash = (window.location.hash || "").replace(/^#/, "").toLowerCase();
    if (initialHash === "albums" || initialHash === "release" || initialHash === "analyze" || initialHash === "lyrics") {
      switchTab(initialHash);
    } else {
      switchTab("create");
    }
    audioEl.loop = state.loopMode === "track";
    syncPlayerQueueUI();
    try {
      const [presets, sys, models, job, analysisJob, lyricsJob] = await Promise.all([
        api("/api/presets"),
        api("/api/system"),
        api("/api/models"),
        api("/api/jobs/current"),
        api("/api/analyses/job"),
        api("/api/lyrics/job"),
      ]);
      renderPresetsAndTags(presets);
      renderSystem(sys);
      renderModels(models);
      renderJob(job);
      renderAnalysisJob(analysisJob);
      renderLyricsJob(lyricsJob);
      await Promise.all([refreshAlbums(), refreshReleases(), refreshAnalyses(), refreshLyrics()]);
      connectEvents();
    } catch (err) {
      toast(`Startup error: ${err.message}`, "error");
    }
  }

  init();
})();
