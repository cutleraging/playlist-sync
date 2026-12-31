"use strict";
async function runRenderTests() {
  const checks=[],calls=[];
  const expect=(condition,message)=>{if(!condition)throw Error(message);checks.push(message);};
  window.pywebview={api:{dispatch:(message)=>{calls.push(message);return Promise.resolve();}}};
  const state={libraryPath:'/Music',capabilities:{audioQC:true},dependencies:{ready:true,missing:[]},playlists:[{id:'p',name:'Songs',service:'YouTube',url:'https://www.youtube.com/playlist?list=fixture'}],replacements:[],run:{active:false,status:'ready',progressKnown:false,downloaded:0,skipped:0,failed:0,playlistStatuses:{}}};
  window.receiveState(state);
  openAudioQC({playlistID:'p',reportID:'a'.repeat(64)});
  expect(calls.at(-1).operation==='details','QC requests stored details without a scan action');
  window.receiveAudioQC({operation:'details',report:{status:'checked',title:'Fixture',profile:'loudness',source_quality:{tier:'hq_stream',codec:'opus',selected:{format_id:'774',abr:259.617},selection:'highest_exposed_rank',alternatives:[]},input:{integrated_lufs:-30,true_peak_dbtp:-1,loudness_range_lu:15},output:{integrated_lufs:-31,true_peak_dbtp:-2,codec:'flac',sample_rate:48000,channels:2},output_status:'headroom_limited',processing_gain_db:-1,source_diagnostics:{findings:[{id:'clip',kind:'suspected_clipping',channel:1,start:1,end:1.01,repairable:true,evidence:'Heuristic flag'}],channels:[],limitation:'Experimental checks'},repair_history:[],warnings:['Source warning retained']}});
  expect(modalRoot.textContent.includes('High-quality stream · opus · 259.617 kbps'),'high-quality audio uses the readable source label');
  expect(modalRoot.textContent.includes('Peak limited'),'headroom-limited result is explicit');
  expect(modalRoot.textContent.includes('Source warning retained'),'source warning stays visible');
  window.receiveAudioQC({operation:'details',report:{status:'checked', title:'Club track', profile:'loudness',
    target_lufs:-10, processing_peak_ceiling_dbtp:-1.5, output_status:'headroom_limited',
    input:{integrated_lufs:-7,true_peak_dbtp:2,short_term_peak_lufs:-6,short_term_start_seconds:1,short_term_timeline_lufs:[-9,-6,null],duration:6},
    output:{integrated_lufs:-10.9,true_peak_dbtp:-1.6,short_term_peak_lufs:-9.9,short_term_start_seconds:1,short_term_timeline_lufs:[-12.9,-9.9,null],duration:6,bass_mono_cancelled:true}}});
  expect(modalRoot.textContent.includes('−1.50 dBTP') || modalRoot.textContent.includes('-1.50 dBTP'),'QC names the configured peak ceiling');
  expect(modalRoot.querySelectorAll('.qc-loudness circle').length===2,'QC plots both loudest windows');
  expect(modalRoot.textContent.includes('Cancels in mono')&&modalRoot.textContent.includes('Peak-to-loudness ratio'),'QC displays bass and dynamics metrics');
  window.receiveAudioQC({operation:'details',report:{status:'checked',title:'Repair fixture',source_diagnostics:{findings:[{id:'clip',kind:'suspected_clipping',channel:1,start:1,end:1.01,repairable:true,evidence:'Heuristic flag'}]}}});
  const prepare=[...modalRoot.querySelectorAll('button')].find(x=>x.textContent==='Create repair preview');prepare.click();
  expect(calls.at(-1).operation==='prepare'&&calls.at(-1).findingID==='clip','repair preparation sends only a stored finding ID');
  expect(!calls.some(x=>x.operation==='apply'),'no automatic repair application');
  const wav='data:audio/wav;base64,UklGRg==';
  window.receiveAudioQC({operation:'prepare',token:'b'.repeat(32),current:wav,candidate:wav,start:0,duration:20,message:'Matched full-track loudness'});
  expect(modalRoot.querySelectorAll('audio').length===2,'current and candidate previews are available');
  expect(modalRoot.textContent.includes('Matched full-track loudness'),'matched comparison is explained');
  const start=modalRoot.querySelector('.qc-seek input');start.value='8';
  [...modalRoot.querySelectorAll('button')].find(x=>x.textContent==='Load this passage').click();
  expect(calls.at(-1).operation==='preview'&&calls.at(-1).start===8,'preview seek is a bounded timestamp request');
  window.receiveAudioQC({operation:'preview',token:'b'.repeat(32),current:wav,candidate:wav,start:8,duration:20});
  [...modalRoot.querySelectorAll('button')].find(x=>x.textContent==='Apply reviewed repair').click();
  expect(calls.at(-1).operation==='apply'&&calls.at(-1).token==='b'.repeat(32),'only explicit Apply requests publication');
  window.receiveAudioQC({operation:'error',message:'The file changed; create another candidate.'});
  expect(modalRoot.textContent.includes('file changed'),'stale candidate error is shown');
  [...modalRoot.querySelectorAll('button')].find(x=>x.textContent==='Discard candidate').click();
  expect(calls.at(-1).operation==='discard','Discard is separate from Apply');
  window.receiveAudioQC({operation:'discard',message:'Discarded'});closeModal();await new Promise(resolve=>setTimeout(resolve,200));
  openAudioQC({playlistID:'p',trackID:'old'});window.receiveAudioQC({operation:'details',report:{status:'legacy',title:'Old file',message:'Current QC unverified; no automatic scan.'}});
  expect(![...modalRoot.querySelectorAll('button')].some(x=>x.textContent==='Create repair preview'),'legacy files have no invented repair findings');
  modalRoot.querySelector('.qc-toolbar [data-action=closeModal]').click();
  await new Promise(resolve=>setTimeout(resolve,220));
  expect(!modalRoot.querySelector('.audio-qc-modal'),'the visible Close button dismisses a song report');
  openAudioQC({playlistID:'p'},'catalog');
  modalRoot.querySelector('.qc-toolbar [data-action=closeModal]').click();
  await new Promise(resolve=>setTimeout(resolve,220));
  window.receiveAudioQC({operation:'catalog',report:{status:'catalog',entries:[]}});
  expect(!modalRoot.querySelector('.audio-qc-modal'),'Close dismisses a loading catalog and ignores late results');
  return {passed:checks.length,checks};
}
