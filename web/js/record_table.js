function renderMemoryPage() {
  const wrap = $('memoryTable');
  const tab = S.memTab;
  if (tab === 'memories') {
    const items = S.memories;

    if (!items.length) { wrap.innerHTML = '<div class="empty">没有匹配的长期记忆</div>'; return; }
    wrap.innerHTML = `<table><thead><tr>
        <th>#</th><th>类型</th><th>内容</th><th>标签</th><th>重要度</th><th>门槛</th><th>建立时间</th><th style="text-align:right">操作</th>
      </tr></thead><tbody>${items.map((m, i) => `<tr>
        <td class="num muted-2">${i + 1}</td>
        <td><span class="badge">${esc(m.memory_type)}</span></td>
        <td class="wrap-anywhere" style="max-width:420px">
          <div class="cell-sub">M${Number(m.short_id)} · ${esc(memoryScopes[m.scope] || m.scope)} · ${esc(m.owner || m.user_id || "共享")} · ${esc(m.source)} · ${esc(m.sources.join(", "))}</div>
          ${esc(m.content)}
          ${m.summary ? `<div class="cell-sub">${esc(m.summary)}</div>` : ''}
        </td>
        <td>${(m.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('') || '<span class="muted-2">—</span>'}</td>
        <td class="num">${fmtNum(m.importance, 2)}</td>
        <td>${Number(m.min_favor) > 0
          ? `<span class="badge accent">${esc(m.min_favor)}</span>`
          : '<span class="muted-2">公开</span>'}</td>
        <td class="muted-2 nowrap">${esc(fmtTime(m.created_at))}</td>
        <td class="actions" data-mid="${esc(m.id)}">
          <button class="tiny" data-op="edit">编辑</button>
          <button class="tiny" data-op="lock">${m.locked?'解锁':'锁定'}</button>
          <button class="tiny" data-op="archive">${m.status==='active'?'归档':'恢复'}</button>
          ${m.status==='active'?'<button class="tiny" data-op="merge">合并</button>':'<button class="tiny danger" data-op="purge">永久删除</button>'}
        </td>
      </tr>`).join('')}</tbody></table>`;
    wrap.querySelectorAll('[data-op]').forEach(btn=>{
      btn.onclick=()=>editRecord(btn.parentElement.dataset.mid,btn.dataset.op);
    });
    return;
  }

  if (tab === 'facts') {
    const items = S.facts;

    if (!items.length) { wrap.innerHTML = '<div class="empty">没有匹配的结构化事实</div>'; return; }
    wrap.innerHTML = `<table><thead><tr>
        <th>#</th><th>主体</th><th>属性</th><th>值</th><th>置信度</th><th>来源</th><th>更新时间</th><th style="text-align:right">操作</th>
      </tr></thead><tbody>${items.map((f, i) => `<tr>
        <td class="num muted-2">${i + 1}</td>
        <td class="cell-name">${esc(f.subject || f.user_id)}</td>
        <td><span class="badge">${esc(f.attribute)}</span></td>
        <td class="wrap-anywhere" style="max-width:360px">${esc(f.value)}</td>
        <td class="num">${fmtNum(f.confidence, 2)}</td>
        <td class="muted-2">${esc(f.source)}</td>
        <td class="muted-2 nowrap">${esc(fmtTime(f.updated_at || f.created_at))}</td>
        <td class="actions"><button class="tiny danger" data-del-fact="${esc(f.id)}">删除</button></td>
      </tr>`).join('')}</tbody></table>`;
    wrap.querySelectorAll('button[data-del-fact]').forEach(btn => {
      btn.addEventListener('click', () => deleteFact(btn.dataset.delFact));
    });
    return;
  }

  const items = S.notes;

  if (!items.length) { wrap.innerHTML = '<div class="empty">没有匹配的笔记</div>'; return; }
  wrap.innerHTML = `<table><thead><tr>
      <th>#</th><th>标题</th><th>内容</th><th>标签</th><th>来源</th><th>更新时间</th><th style="text-align:right">操作</th>
    </tr></thead><tbody>${items.map((n, i) => `<tr>
      <td class="num muted-2">${i + 1}</td>
      <td class="cell-name">${esc(n.title || '（无标题）')}</td>
      <td class="wrap-anywhere" style="max-width:420px">${esc(n.content)}</td>
      <td>${(n.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('') || '<span class="muted-2">—</span>'}</td>
      <td class="muted-2">${esc(n.source)}</td>
      <td class="muted-2 nowrap">${esc(fmtTime(n.updated_at || n.created_at))}</td>
      <td class="actions"><button class="tiny danger" data-del-note="${esc(n.id)}">删除</button></td>
    </tr>`).join('')}</tbody></table>`;
  wrap.querySelectorAll('button[data-del-note]').forEach(btn => {
    btn.addEventListener('click', () => deleteNote(btn.dataset.delNote));
  });
}

/* ---------------------------------------------------------- 规则与门控页 */

