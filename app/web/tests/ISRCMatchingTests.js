"use strict";
async function runRenderTests() {
  const checks = [], calls = [];
  const expect = (condition, label) => { if (!condition) throw Error(label); checks.push(label); };
  window.pywebview = { api: { dispatch: message => { calls.push(message); return Promise.resolve(); } } };
  const track = {id:'spotify:one#1', sourceID:'one', title:'Known recording', artist:'Known artist', present:true,
    downloadState:'missing', reviewIDs:[], matchMethod:'musicbrainz_isrc', matchISRCs:['GBARL8700052','USAT21601138'],
    matchEvidenceURL:'https://musicbrainz.org/recording/8f3471b5-7e6a-48da-86a9-c1c07a0f47ae'};
  const fixture = {capabilities:{playlistLibrary:true},libraryPath:'/Music',dependencies:{ready:true,missing:[]},
    preferences:{},libraryCheck:{active:false},replacements:[],
    playlists:[{id:'p',name:'Spotify sample',service:'Spotify',url:'https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M'}],
    inventory:{playlists:{p:{tracks:[track]}}}, run:{active:false,status:'ready',playlistStatuses:{},activeTracks:[]}};
  window.receiveState(structuredClone(fixture));
  libraryRepairs.add(libraryTrackToken('p',track.id));renderLibraryShell();
  expect(app.textContent.includes('MusicBrainz ISRC cross-reference'),'cross-references have a distinct evidence label');
  expect(app.textContent.includes('GBARL8700052, USAT21601138'),'all associated recording codes remain visible');
  expect([...app.querySelectorAll('a')].some(link=>link.textContent==='View recording reference'&&link.href===track.matchEvidenceURL),'the recording reference is inspectable');
  const exact=structuredClone(fixture);exact.inventory.playlists.p.tracks[0].matchMethod='isrc';window.receiveState(exact);
  expect(app.textContent.includes('Recording match: ISRC match'),'explicit code equality has its own label');
  expect(![...app.querySelectorAll('a')].some(link=>link.textContent==='View recording reference'),'direct equality does not claim a MusicBrainz reference');
  const fallback=structuredClone(fixture);Object.assign(fallback.inventory.playlists.p.tracks[0],{matchMethod:'metadata',matchISRCs:[]});window.receiveState(fallback);
  expect(app.textContent.includes('Recording match: Metadata match'),'metadata fallback is visible');
  expect(!app.textContent.includes('GBARL8700052'),'metadata fallback does not display unrelated code evidence');
  const unsafe=structuredClone(fixture);unsafe.inventory.playlists.p.tracks[0].matchEvidenceURL='https://evil.test/recording/reference';window.receiveState(unsafe);
  expect(![...app.querySelectorAll('a')].some(link=>link.textContent==='View recording reference'),'reference links are restricted to recording pages');
  expect(!calls.some(message=>/download|sync/i.test(message.action)),'inspecting evidence does not start a download');
  return {passed:checks.length,checks};
}
