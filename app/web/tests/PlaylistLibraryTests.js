"use strict";
async function runRenderTests() {
  const checks=[],calls=[];
  const expect=(condition,message)=>{if(!condition)throw Error(message);checks.push(message);};
  window.pywebview={api:{dispatch:body=>{calls.push(body);return Promise.resolve();}}};
  const fixture={capabilities:{playlistLibrary:true},libraryPath:'/Music',dependencies:{ready:true,missing:[]},
    preferences:{parallelDownloads:3,audioProfile:'balanced',targetLoudness:-16},libraryCheck:{active:false},
    playlists:[{id:'p',name:'Glass Cafe',service:'SoundCloud',url:'https://soundcloud.com/fixture/sets/glass'},{id:'q',name:'Late hours',service:'YouTube',url:'https://youtube.com/playlist?list=fixture'}],
    inventory:{playlists:{p:{checkedAt:'2026-11-04T18:00:00Z',tracks:[
      {id:'sc:1#1',sourceID:'1',title:'First',artist:'Known artist',present:true,downloadState:'downloaded',localPath:'Glass Cafe/First.m4a',reviewIDs:[]},
      {id:'sc:2#1',sourceID:'2',title:'New song',artist:'New artist',present:true,downloadState:'missing',isNew:true,reviewIDs:[]},
      {id:'sc:3#1',sourceID:'3',title:'Restricted song',artist:'Another artist',present:true,downloadState:'missing',issue:'Original unavailable',reviewIDs:['r']},
      {id:'sc:4#1',sourceID:'4',title:'Removed song',artist:'Known artist',present:false,downloadState:'downloaded',reviewIDs:[]}
    ]},q:{tracks:[]}}},
    replacements:[{id:'r',kind:'drm',playlist:'Glass Cafe',title:'Restricted song',sourceID:'3',originalURL:'https://soundcloud.com/fixture/song',candidateURL:'https://www.youtube.com/watch?v=candidate',candidateTitle:'Suggested recording',status:'pending',selectedForSync:false}],
    run:{active:false,status:'ready',playlistStatuses:{},activeTracks:[]}};
  window.receiveState(structuredClone(fixture));
  expect(!document.querySelector('.tabbar'),'playlist and review tabs are replaced by the unified library');
  expect(document.querySelectorAll('.library-playlist').length===2,'all playlist cards remain visible');
  expect(document.querySelector('.library-summary').textContent.includes('3 songs'),'removed tracks are excluded from current totals');
  expect(document.querySelector('.library-summary').textContent.includes('1 downloaded'),'downloaded summary uses inventory files');
  expect(document.querySelector('.library-summary').textContent.includes('2 missing'),'missing and downloaded totals are separate');
  expect(document.querySelector('.library-summary').textContent.includes('1 issue'),'issues are a separate indicator');
  expect(document.querySelector('.library-new')?.textContent==='New','newly discovered missing songs are marked');
  document.getElementById('openPlaylistFolder-p').click();
  expect(calls.at(-1).action==='openPlaylistFolder'&&calls.at(-1).id==='p','Finder action identifies one playlist');
  document.getElementById('checkUpdates').click();
  expect(calls.at(-1).action==='checkUpdates','check updates has its own bridge action');
  document.getElementById('library-playlist-q').click();
  expect(document.querySelectorAll('.library-playlist.expanded').length===2,'several playlists can remain expanded');
  const select=document.querySelector('[data-track-id="sc:2#1"].library-track-select');select.click();
  expect(document.querySelector('.library-selection').textContent.includes('1 song selected'),'song selection exposes bulk controls');
  const search=document.getElementById('library-search');search.focus();search.value='Restricted';search.dispatchEvent(new Event('input',{bubbles:true}));
  expect(document.querySelectorAll('.library-track').length===1,'search finds songs and artists across playlists');
  expect(!document.querySelector('.library-selection').hidden,'hidden selections remain explicit');
  document.getElementById('downloadSelected').click();
  expect(calls.at(-1).action==='downloadTracks'&&calls.at(-1).tracks[0].trackID==='sc:2#1','bulk selection downloads exact song identities without approving candidates');
  document.getElementById('clearLibrarySelection').click();
  expect(document.querySelector('.library-selection').hidden,'clear selection updates the selection controls');
  document.getElementById('library-search').value='';document.getElementById('library-search').dispatchEvent(new Event('input',{bubbles:true}));
  expect(!document.querySelector('[data-track-id="sc:2#1"].library-track-select').checked,'clearing hidden selection updates the native checkbox property');
  document.getElementById('reviewSyncErrors').click();
  expect(document.querySelectorAll('.library-track').length===1&&document.querySelector('.library-song-title').textContent==='Restricted song','review errors filters the same playlist view');
  document.querySelector('[data-action="toggleLibraryRepair"]').click();
  expect(Boolean(document.querySelector('.library-track-details .review-card')),'replacement approval lives inside its song');
  document.querySelector('.review-approval input').click();
  expect(calls.at(-1).action==='setReplacementApproval'&&calls.at(-1).id==='r','approval is explicit and separate from song selection');
  document.querySelector('[data-action="searchLibraryReplacement"]').click();
  expect(calls.at(-1).action==='searchReplacement'&&calls.at(-1).tracks[0].playlistID==='p','replacement search is scoped to a song');
  document.querySelector('[data-action="retryLibraryOriginal"]').click();
  expect(calls.at(-1).action==='retryOriginal','retrying the original is distinct from downloading an approved replacement');
  document.querySelector('[data-action="addLibraryReplacement"]').click();
  expect(calls.at(-1).action==='prepareReplacement','manual repair validates the source through the native inventory');
  const next=structuredClone(fixture);next.run={...fixture.run,active:true,status:'running',activeTracks:[{id:'Glass Cafe:soundcloud:3',playlist:'Glass Cafe',progress:32,phase:'Downloading'}]};
  window.receiveState(next);
  const retained=document.querySelector('.library-song-title');
  next.run.activeTracks[0].progress=63;window.receiveLibraryProgress(structuredClone(next.run));
  expect(document.querySelector('.library-song-title')===retained,'track progress retains playlist DOM nodes');
  expect(document.querySelector('.library-track-activity').textContent.includes('63%'),'live activity updates inside the song row');
  expect(document.getElementById('showAccounts').disabled,'conflicting account changes are disabled during downloads');
  const ids=[...document.querySelectorAll('[id]')].map(node=>node.id);
  expect(new Set(ids).size===ids.length,'the unified screen has no duplicate element IDs');
  libraryFilter='all';playlistQuery='';libraryRepairs.clear();window.receiveState(structuredClone(fixture));
  expect(app.querySelectorAll('.library-track').length===4 && app.querySelectorAll('.library-playlist').length===2,`reset restores all playlist rows: ${app.querySelectorAll('.library-track').length} tracks, ${app.querySelectorAll('.library-playlist').length} playlists, filter=${libraryFilter}, query=${playlistQuery}`);
  const width=document.documentElement.clientWidth;
  expect(document.documentElement.scrollWidth<=width+1,'the library does not overflow at this viewport width');
  const large=structuredClone(fixture);
  large.playlists=Array.from({length:60},(_,i)=>({id:`large-${i}`,name:`Playlist ${i}`,service:'SoundCloud',url:`https://soundcloud.com/fixture/sets/${i}`}));
  large.inventory={playlists:{}};
  for(const playlist of large.playlists)large.inventory.playlists[playlist.id]={checkedAt:'2026-11-04T18:00:00Z',tracks:Array.from({length:100},(_,i)=>({id:`track-${i}`,sourceID:String(i),title:`Song ${i}`,artist:'Artist',present:true,downloadState:'missing',reviewIDs:[]}))};
  libraryExpanded.clear();libraryExpanded.add('large-0');window.receiveState(large);
  expect(app.querySelectorAll('.library-track').length===100,'collapsed playlists do not render all 6000 song rows');
  const largeTrack=app.querySelector('.library-track');
  window.receiveLibraryProgress({...large.run,progress:23});
  expect(app.querySelector('.library-track')===largeTrack,'large-library progress preserves song nodes');
  libraryExpanded.clear();libraryExpanded.add('p');window.receiveState(structuredClone(fixture));
  for (const animation of document.getAnimations()) { try { animation.finish(); } catch {} }
  await new Promise(resolve=>setTimeout(resolve,30));
  return {passed:checks.length,checks};
}
