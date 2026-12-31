let recordOffset=0, recordRequest=0, inputTimer;
const pageSize=50;
async function loadMemoryData() {
  const channel=S.chatKey, seq=++recordRequest, tab=S.memTab;
  if (!channel || !TOKEN) {
    $('memoryTable').textContent='请使用管理员身份登录并选择频道';
    return;
  }
  $('memoryTable').textContent='正在读取…';
  $('recordState').hidden=tab!=='memories';
  try {
    const result=await api('/records/'+tab,{query:{
      chat_key:channel,limit:pageSize,offset:recordOffset,query:S.memoryFilter,
      status:tab==='memories'?$('recordState').value:'active'
    }});
    if (seq!==recordRequest || channel!==S.chatKey) return;
    if (recordOffset && !result.items.length) {recordOffset=0;return loadMemoryData();}
    S[tab]=result.items;
    S.memoryError='';
    $('prevRecords').disabled=recordOffset===0;
    $('nextRecords').disabled=recordOffset+pageSize>=result.total;
    $('memoryCount').textContent=(result.total?(recordOffset+1)+'–'+(recordOffset+result.items.length):'0')+' / '+result.total;
    if (tab==='memory_audit') {
      $('memoryTable').innerHTML='<table><tbody>'+result.items.map(r=>'<tr><td>'+esc(fmtTime(r.created_at||r.updated_at))+'</td><td>'+esc(r.action)+'</td><td>'+esc(r.memory_id)+'</td></tr>').join('')+'</tbody></table>';
    } else renderMemoryPage();
  } catch(e) {
    if (seq===recordRequest) $('memoryTable').textContent='读取失败 · '+e.message;
  }
}

async function editRecord(id,action) {
  const row=S.memories.find(r=>r.id===id);
  if(!row || row.chat_key!==S.chatKey) return;
  const query={chat_key:S.chatKey}, body={};
  try {
    if(action==='merge'){
      const other=prompt('保留此条正文，请输入需合并归档的另一条记忆编号');
      if (!other || !confirm('合并来源与标签，并归档 M'+other.replace(/^M/i,'')+'？')) return;
      await api('/merge',{method:'POST',query:{...query,keep:id,other:other.replace(/^M/i,'')}});
    } else if(action==='purge'){
      if(prompt('永久删除无法撤销。请输入 M'+row.short_id)!=='M'+row.short_id) return;
      await api('/memories/'+encodeURIComponent(id),{method:'DELETE',query:{...query,confirm:id}});
    } else {
      if (action==='edit') return openMemoryEditor(row);
      if(action==='lock') body.locked=!row.locked;
      else body.status=row.status==='active'?'archived':'active';
      await api('/memories/'+encodeURIComponent(id),{query,method:'PATCH',body});
    }
    await loadMemoryData();
  } catch(e){toast('未更改 · '+e.message);}
}


const memoryScopes = {
  personal:'L1 · 本会话个人', local_low:'L1 · 降级保留',
  shared:'L2 · 本频道共享', cross:'L3 · 跨会话个人'
};
const scopeHints = {
  personal:'仅在当前会话中向归属用户召回。',
  local_low:'本会话个人记忆。更改等级时，重要度仍按下方数值保存。',
  shared:'本频道其他成员也可能触发这条记忆。原始归属仍保留。',
  cross:'仅归属用户本人可跨群聊和私聊触发，按来源会话的好感度判定。群内回复可能被其他人看到。'
};

function openMemoryEditor(row) {
  const dialog=$('memoryEditor'), form=$('meForm'), level=$('meScope');
  const save=$('meSave'), cancel=$('meCancel'), error=$('meError');
  const owner=row.owner || row.user_id;
  $('meTitle').textContent='编辑长期记忆 · M'+row.short_id;
  $('meOwner').textContent=row.chat_key+' · 归属 '+(owner || '未知');
  $('meContent').value=row.content;
  $('meSummary').value=row.summary||'';
  $('meTags').value=(row.tags||[]).join('，');
  const tagText=$('meTags').value;
  $('meType').value=row.memory_type;
  level.value=row.scope;
  for (const option of level.options) {
    if (['personal','cross'].includes(option.value)) option.disabled=!owner;
    if (option.value==='local_low') option.hidden=row.scope!=='local_low';
  }
  level.onchange=()=>{
    $('meConfirmRow').hidden=level.value===row.scope;
    $('meConfirm').checked=false;
    $('meHint').textContent=(scopeHints[level.value]||'')+
    (owner?'':' 缺少原始归属，不能改为个人记忆。'); };
  level.onchange();
  $('meImportance').value=row.importance;
  $('meConfidence').value=row.confidence;
  $('meFavor').value=row.min_favor;
  $('meLocked').checked=Boolean(row.locked);
  error.textContent='';
  cancel.onclick=()=>dialog.close();
  dialog.oncancel=e=>{if(save.disabled)e.preventDefault();};
  form.onsubmit=async e=>{
    e.preventDefault();
    if(save.disabled)return;
    error.textContent='';
    if(row.chat_key!==S.chatKey){error.textContent='频道已切换，请重新打开记录。';return;}
    const values={
      content:$('meContent').value.trim(), summary:$('meSummary').value.trim(),
      importance:Number($('meImportance').value), confidence:Number($('meConfidence').value),
      min_favor:Number($('meFavor').value), locked:$('meLocked').checked,
      scope:level.value, memory_type:$('meType').value||row.memory_type
    };
    if(!values.content){error.textContent='正文不能为空。';return;}
    const body={};
    for(const [key,value] of Object.entries(values)){
      if(value!==(key==='locked'?Boolean(row.locked):row[key])) body[key]=value;
    }
    if(tagText!==$('meTags').value){
      body.tags=[...new Set($('meTags').value.split(/[,，;；]/).map(t=>t.trim().toLowerCase()).filter(Boolean))];
      if(body.tags.length>32){error.textContent='最多允许 32 个标签。';return;}
    }
    if(!Object.keys(body).length){dialog.close();return;}
    if(body.scope && !$('meConfirm').checked){
      error.textContent='请先确认新的可见范围。';
      $('meConfirm').focus();
      return;
    }
    body.expected_updated_at=row.updated_at;
    save.disabled=cancel.disabled=true;
    try{
      await api('/memories/'+encodeURIComponent(row.id),{method:'PATCH',query:{chat_key:row.chat_key},body});
      dialog.close();
      toast('已保存 M'+row.short_id);
      await loadMemoryData();
    }catch(err){error.textContent='保存失败 · '+err.message;}
    finally{save.disabled=cancel.disabled=false;}
  };
  dialog.showModal();
}
