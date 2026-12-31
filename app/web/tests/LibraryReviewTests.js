"use strict";
async function runRenderTests() {
  const checks = [], calls = [];
  const expect = (value, text) => { if (!value) throw Error(text); checks.push(text); };
  window.pywebview = { api: { dispatch: (body) => { calls.push(body); return Promise.resolve(); } } };
  const fixture = { libraryPath: '/Music', dependencies: { ready: true, missing: [] },
    preferences: { parallelDownloads: 3, audioProfile: 'balanced', targetLoudness: -16 },
    playlists: [{id:'b',name:'Zulu',service:'SoundCloud',url:'https://soundcloud.com/test/sets/b',addedAt:'2026-10-01T00:00:00Z'},
      {id:'a',name:'Alpha',service:'YouTube',url:'https://youtube.com/playlist?list=x',addedAt:'2026-11-01T00:00:00Z'}],
    run: {active:false,status:'ready',playlistStatuses:{}}, activeTab:'review',
    replacements: [{id:'missing',kind:'drm',title:'Unavailable track',playlist:'Halloween DnB',originalURL:'',sourcePlaylistURL:'https://soundcloud.com/fixture/sets/halloween',candidateURL:'',status:'pending',sourceID:'1284621163',notes:'SoundCloud track was not resolved from the playlist metadata'},
      {id:'known',kind:'youtube',title:'Blue hour',playlist:'Night music',originalURL:'https://youtube.com/watch?v=abcdefghijk',candidateURL:'https://soundcloud.com/test/blue',candidateTitle:'Blue hour',status:'pending'}] };
  window.receiveState(structuredClone(fixture));
  expect(document.querySelector('.review-title').textContent.includes('1284621163'), 'unresolved tracks show their known source ID instead of a generic title');
  expect(document.querySelector('.status-label').textContent.includes('Needs a link'), 'no-candidate tracks have an actionable status');
  expect(document.querySelectorAll('.review-group').length===2,'review cards are grouped by playlist');
  const search=document.getElementById('review-search'); expect(Boolean(search),'review has a labelled search');
  search.value='blue';search.dispatchEvent(new Event('input'));
  expect(document.querySelectorAll('.review-card').length===1 && document.querySelector('.review-title').textContent==='Blue hour','review search filters songs across playlist groups');
  document.getElementById('review-select-all').click();
  expect(calls.at(-1).ids.length===1 && calls.at(-1).ids[0]==='known','select all shown sends only the visible candidate IDs');
  search.value='1284621163';search.dispatchEvent(new Event('input'));
  expect(document.querySelectorAll('.review-card').length===1,'review search finds unresolved tracks by ID');
  document.querySelector('[data-action="editReplacement"]').click();
  expect(Boolean(document.getElementById('replacement-url')),'unresolved tracks expose a replacement-link form');
  document.getElementById('replacement-url').value='https://www.youtube.com/watch?v=abcdefghijk';
  document.querySelector('#modal-root form').requestSubmit();
  expect(calls.at(-1).action==='saveReplacementLink' && calls.at(-1).id==='missing','manual links save to review without approval or download');
  window.receiveNotice({error:'Fixture: invalid link'});
  expect(!document.querySelector('#modal-root [type="submit"]').disabled,'a rejected link can be corrected without reopening the form');
  document.getElementById('closeModal')?.click();await new Promise(r=>setTimeout(r,220));
  setTab('playlists');
  const sort=document.getElementById('playlist-sort');expect(Boolean(sort),'playlist organization has a labelled sort control');
  sort.value='service';sort.dispatchEvent(new Event('change'));
  expect(calls.at(-1).action==='setPlaylistSort','playlist sort selection is persisted through the bridge');
  expect(document.querySelector('.playlist-row').dataset.key==='b','service sort groups SoundCloud before YouTube');
  sort.value='added';sort.dispatchEvent(new Event('change'));
  expect(document.querySelector('.playlist-row').dataset.key==='a','recently added sort puts newest first');
  document.getElementById('showPreferences').click();
  const cleanup=document.getElementById('clean-song-names');expect(cleanup?.checked,'song-name cleanup defaults on for old settings');
  expect(Boolean(document.getElementById('download-retries')) && Boolean(document.getElementById('socket-timeout')),'key downloader controls are exposed');
  cleanup.checked=false;document.querySelector('.preferences-modal form').requestSubmit();
  expect(calls.at(-1).cleanSongNames===false,'turning cleanup off reaches native settings');
  await new Promise(r=>setTimeout(r,220));
  const large=structuredClone(fixture);large.activeTab='playlists';large.playlists=Array.from({length:80},(_,i)=>({id:`large-${i}`,name:`Playlist ${i}`,service:'SoundCloud',url:`https://soundcloud.com/fixture/sets/${i}`}));
  window.receiveState(large);
  window.scrollTo(0, document.documentElement.scrollHeight);
  await new Promise(r=>setTimeout(r,50));
  expect(window.scrollY>500,'folder visibility is tested after scrolling a large library');
  const folder=document.getElementById('chooseLibrary').getBoundingClientRect();
  expect(folder.top>=0 && folder.bottom<=innerHeight,'music-folder actions remain visible when the page scrolls');
  window.scrollTo(0,0);
  reviewQuery='';window.receiveState(fixture);
  await new Promise(r=>setTimeout(r,200));
  return {passed:checks.length,checks};
}
