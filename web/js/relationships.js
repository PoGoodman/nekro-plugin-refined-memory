let stageRequest = 0;

// Each editor owns its submit button. Replacing the editor detaches the old one.
async function saveRelation(body) {
  const button = $('mOk');
  if (!button || button.disabled || body.chat_key !== S.chatKey) return;
  button.disabled = true;
  try {
    const result = await api('/favor', {method:'POST', body});
    if (!button.isConnected) return;
    closeModal();
    return result;
  } catch (error) {
    if (button.isConnected) {
      button.disabled = false;
      throw error;
    }
  }
}

async function reloadProfile(chat, userId) {
  const drawer = S.drawer;
  if (chat !== S.chatKey || await loadFavors() === false) return;
  if (drawer && S.drawer === drawer && drawer.userId === userId) await openDrawer(userId);
  if (S.page === 'events') await loadEvents(S.activeUser);
}

async function askStage(userId) {
  const chat = S.chatKey, seq = ++stageRequest;
  const profile = findProfile(userId);
  const current = profile ? profile.stage : (S.meta ? S.meta.favor.default_stage : '中立');
  const currentHint = profile ? (profile.interaction_hint || '') : '';

  /* 同步范围要靠后端算（它才知道这个群挂了几份实例档案）。拿不到就退化成
     「只改当前频道」，不阻断主流程。 */
  let scopes = null;
  if (S.chatKey) {
    try {
      scopes = await api('/favor/scopes', { query: { chat_key: chat, user_id: userId } });
    } catch (error) {
      scopes = null;
    }
  }
  if (chat !== S.chatKey || seq !== stageRequest) return;
  const instances = scopes && Array.isArray(scopes.instances) ? scopes.instances : [];
  const others = scopes && Array.isArray(scopes.others) ? scopes.others : [];
  const siblings = instances.filter(item => !item.is_current);
  const modes = [
    { key: 'channel', label: '仅当前频道', note: '只影响下拉里选中的这一个频道', disabled: false },
    {
      key: 'instances',
      label: siblings.length ? `同群的其它实例（另 ${siblings.length} 个频道）` : '同群的其它实例（无）',
      note: '同一个群被多个账号同时接收时，只改一个实例会出现「这边改了、那边还是旧态度」',
      disabled: siblings.length === 0,
    },
    {
      key: 'all',
      label: others.length ? `该用户的所有频道（另 ${others.length} 个频道）` : '该用户的所有频道（无）',
      note: '连其它群与私聊一起改，适合「这个人在哪都该是同一个态度」',
      disabled: others.length === 0,
    },
  ];
  const defaultMode = 'channel';
  const drift = new Set(instances.filter(item => item.has_profile).map(item => item.stage));

  openModal(`
    <div class="modal-head">
      <h3>设定关系阶段</h3>
      <p>${esc(displayOf(userId))} · <span class="mono">${esc(userId)}</span></p>
    </div>
    <div class="modal-body">
      <div class="field">
        <label>目标阶段</label>
        <select id="mStage">${STAGE_NAMES.map(name => `<option value="${esc(name)}"${name === current ? ' selected' : ''}>${esc(name)}</option>`).join('')}</select>
        <div class="hint">人工设定会重置阶段内证据，并以「人工设定」记一条事件流水。</div>
      </div>
      ${instances.length > 1 ? `
      <div class="field">
        <label>同群各实例当前阶段</label>
        <div style="border:1px solid var(--border);border-radius:10px;overflow:hidden">
          ${instances.map(item => `
            <div style="display:flex;align-items:center;gap:10px;padding:6px 10px;border-top:1px solid var(--border)">
              <span class="mono" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px">${esc(item.chat_key)}</span>
              <span style="font-size:12px;font-weight:600;color:${item.has_profile && item.stage !== current ? 'var(--red)' : 'inherit'}">${item.has_profile ? esc(item.stage) : '未建档'}</span>
            </div>`).join('')}
        </div>
        <div class="hint">${drift.size > 1
          ? '各实例阶段<strong style="color:var(--red)">不一致</strong>：选中的账号改了，别的账号回话时仍是旧态度。建议用「同群的其它实例」一起改。'
          : '各实例阶段一致。'}</div>
      </div>` : ''}
      <div class="field">
        <label>应用范围</label>
        <div style="display:flex;flex-direction:column;gap:6px">
          ${modes.map(mode => `
            <label style="display:flex;gap:8px;align-items:flex-start;padding:7px 10px;border:1px solid var(--border);border-radius:10px;${mode.disabled ? 'opacity:.45' : 'cursor:pointer'}">
              <input type="radio" name="mSync" value="${mode.key}"${mode.key === defaultMode ? ' checked' : ''}${mode.disabled ? ' disabled' : ''} style="margin-top:3px" />
              <span style="min-width:0">
                <b style="font-size:12.5px">${esc(mode.label)}</b>
                <em style="display:block;font-style:normal;font-size:11.5px;opacity:.7;margin-top:2px">${esc(mode.note)}</em>
              </span>
            </label>`).join('')}
        </div>
      </div>
      <div class="field">
        <label>互动基调（可选）</label>
        <input type="text" id="mHint" value="${esc(currentHint)}" placeholder="留空 = 按所选阶段自动生成" />
        <div class="hint">填了会覆盖阶段自带的基调；换阶段会自动清空，留空即恢复按阶段自动。</div>
      </div>
      <div class="field">
        <label>理由（可选）</label>
        <input type="text" id="mReason" placeholder="例如：人工校准 / 老群友补档" />
      </div>
    </div>
    <div class="modal-foot">
      <button id="mCancel">取消</button>
      <button class="primary" id="mOk">保存</button>
    </div>`, modal => {
    $('mCancel').addEventListener('click', closeModal);
    /* 旧基调属于旧阶段：一换阶段就把输入框清掉，避免把旧语气带到新阶段上 */
    $('mStage').addEventListener('change', event => {
      if (event.target.value !== current) $('mHint').value = '';
    });
    $('mOk').addEventListener('click', async () => {
      if (chat !== S.chatKey) return closeModal();
      const stage = $('mStage').value;
      const picked = modal.querySelector('input[name="mSync"]:checked');
      const reason = $('mReason').value.trim() || 'WebUI 人工设定关系阶段';
      try {
        const res = await saveRelation({
          chat_key: chat, user_id: userId, stage, sync: picked ? picked.value : 'channel',
          interaction_hint: $('mHint').value.trim(), reason, display_name: displayOf(userId),
        });
        if (!res) return;
        const count = Array.isArray(res.affected) ? res.affected.length : 1;
        toast(count > 1
          ? `已把 ${displayOf(userId)} 设定为「${stage}」，同步 ${count} 个频道`
          : `已把 ${displayOf(userId)} 设定为「${stage}」`);
        await reloadProfile(chat, userId);
      } catch (error) {
        toast('设定失败：' + error.message);
      }
    });
  });
}

function askEvent(userId) {
  const chat = S.chatKey;
  const target = userId || S.activeUser;
  if (!target) { toast('请先选择一个用户'); return; }
  const kinds = S.meta ? S.meta.event_kinds : [];
  const pos = kinds.filter(k => k.polarity > 0);
  const neg = kinds.filter(k => k.polarity < 0);
  const opt = list => list.map(k => `<option value="${esc(k.key)}">${esc(k.label)}（${esc(k.key)} · ${fmtNum(k.weight, 1)}）</option>`).join('');
  const severity = S.meta ? S.meta.severity : { labels: { 1: '轻微', 2: '明显', 3: '严重' } };

  openModal(`
    <div class="modal-head">
      <h3>记录关系事件</h3>
      <p>${esc(displayOf(target))} · <span class="mono">${esc(target)}</span></p>
    </div>
    <div class="modal-body">
      <div class="field">
        <label>事件类型</label>
        <select id="mKind">
          <optgroup label="正向">${opt(pos)}</optgroup>
          <optgroup label="负向">${opt(neg)}</optgroup>
        </select>
      </div>
      <div class="field">
        <label>严重度</label>
        <div class="radio-row" id="mSevRow">
          ${Object.keys(severity.labels).map(level => `
            <label class="${Number(level) === 2 ? 'on' : ''}">
              <input type="radio" name="mSev" value="${level}"${Number(level) === 2 ? ' checked' : ''} />
              ${esc(severity.labels[level])}
            </label>`).join('')}
        </div>
      </div>
      <div class="field">
        <label>具体证据</label>
        <textarea id="mEvidence" placeholder="写明具体发生了什么，例如「帮我把服务器上的报错日志翻出来定位了问题」"></textarea>
        <div class="hint">同一用户两次事件之间有最小间隔限制，超限会被状态机拒绝。</div>
      </div>
    </div>
    <div class="modal-foot">
      <button id="mCancel">取消</button>
      <button class="primary" id="mOk">记录</button>
    </div>`, modal => {
    $('mCancel').addEventListener('click', closeModal);
    modal.querySelectorAll('#mSevRow label').forEach(label => {
      label.addEventListener('click', () => {
        modal.querySelectorAll('#mSevRow label').forEach(other => other.classList.remove('on'));
        label.classList.add('on');
      });
    });
    $('mOk').addEventListener('click', async () => {
      if (chat !== S.chatKey) return closeModal();
      const kind = $('mKind').value;
      const severityValue = Number((modal.querySelector('input[name=mSev]:checked') || {}).value || 2);
      const evidence = $('mEvidence').value.trim();
      try {
        const res = await saveRelation({
          chat_key: chat, user_id: target, kind, severity: severityValue, evidence, display_name: displayOf(target),
        });
        if (!res) return;
        const move = res.transition && res.transition.direction
          ? `（${res.transition.direction > 0 ? '关系升温' : '关系降温'} → ${res.transition.stage}）` : '';
        toast(`已记录事件${move}`);
        await reloadProfile(chat, target);
      } catch (error) {
        toast('记录失败：' + error.message);
      }
    });
  });
}

function askNewProfile() {
  const chat = S.chatKey;
  openModal(`
    <div class="modal-head">
      <h3>新建 / 设定档案</h3>
      <p>为某个 user_id 直接建一条关系档案并设定阶段。</p>
    </div>
    <div class="modal-body">
      <div class="field">
        <label>user_id</label>
        <input type="text" id="mUser" placeholder="例如 101" />
      </div>
      <div class="field">
        <label>昵称（可选）</label>
        <input type="text" id="mName" placeholder="展示用昵称" />
      </div>
      <div class="field">
        <label>目标阶段</label>
        <select id="mStage">${STAGE_NAMES.map(name => `<option value="${esc(name)}"${name === '中立' ? ' selected' : ''}>${esc(name)}</option>`).join('')}</select>
      </div>
    </div>
    <div class="modal-foot">
      <button id="mCancel">取消</button>
      <button class="primary" id="mOk">保存</button>
    </div>`, modal => {
    $('mCancel').addEventListener('click', closeModal);
    $('mOk').addEventListener('click', async () => {
      if (chat !== S.chatKey) return closeModal();
      const userId = $('mUser').value.trim();
      if (!userId) { toast('请填写 user_id'); return; }
      try {
        const res = await saveRelation({
          chat_key: chat, user_id: userId, stage: $('mStage').value,
          display_name: $('mName').value.trim(), reason: 'WebUI 人工建档',
        });
        if (!res) return;
        toast('已保存');
        await reloadProfile(chat, userId);
      } catch (error) {
        toast('保存失败：' + error.message);
      }
    });
  });
}

async function deleteProfile(userId) {
  const chat = S.chatKey;
  if (!confirm(`确认删除 ${displayOf(userId)} 的关系档案与全部事件历史？\n\n此操作不可恢复。`)) return;
  try {
    await api('/favor', { method: 'DELETE', query: { chat_key: chat, user_id: userId } });
    toast('已删除档案');
    if (chat !== S.chatKey) return;
    if (S.drawer?.userId === userId) closeDrawer();
    await reloadProfile(chat, userId);
  } catch (error) {
    toast('删除失败：' + error.message);
  }
}

