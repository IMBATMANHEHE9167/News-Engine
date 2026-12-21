"""Exercise the generated explorer offline in the runner's browser."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess


source = Path('graph-preview/index.html').read_text(encoding='utf-8')
test = """
function check(ok){if(!ok)throw Error('Graph control failed')}
check(el('list').children.length===25 && el('status').value==='counted');
el('next').click();check(offset===25);
el('prev').click();check(offset===0);
const first=cases.find(c=>c.status==='follow-up');
el('status').value='follow-up';
el('category').value=first.category;
el('year').value=year(first);
el('stage').value=first.reports[0].stage||'unknown';
el('query').value=first.reports[0].id;
el('query').dispatchEvent(new Event('input',{bubbles:true}));
check(el('list').textContent.includes('#'+first.id));
const details=el('list').querySelector('details');
details.querySelector('summary').click();check(details.open);
el('query').value='impossible query with no matches';render();
check(el('page').textContent==='No matches' && el('next').disabled);
el('reset').click();check(el('list').children.length===25 && !el('query').value);
for(const shared of [true,false]){
const fits=l=>!l.same&&Boolean(l.common.length)===shared;
const linkedCase=cases.find(c=>c.status==='counted'&&c.links.some(fits));
const edge=linkedCase.links.find(fits);
el('links').value=linkedCase.link_status;el('query').value=linkedCase.id;
el('links').dispatchEvent(new Event('input',{bubbles:true}));
const linkPanel=el('list').querySelector('section details');
check(linkPanel&&!linkPanel.querySelector('div'));
linkPanel.parentElement.parentElement.open=true;
linkPanel.querySelector('summary').click();check(linkPanel.open);
linkPanel.dispatchEvent(new Event('toggle'));
check(linkPanel.textContent.includes('#'+edge.left+' and #'+edge.right+' · '+edge.review));
check(linkPanel.querySelector('div').textContent.includes('different incidents'));
const pair=[...linkPanel.querySelectorAll('div')].find(d=>d.textContent.startsWith('#'+edge.left+' and #'+edge.right+' ·'));
check(pair.querySelector('small').textContent.includes(shared?'Both matched #'+edge.common[0]:'No shared match'));
linkPanel.dispatchEvent(new Event('toggle'));
check(linkPanel.querySelectorAll('div').length===linkedCase.links.length);
el('reset').click();check(!el('links').value);
}
const reviewed=cases.filter(c=>c.status==='counted').flatMap(c=>c.reports).find(r=>r.candidate);
check(reviewed && !reviewed.force && reviewed.publishers.length>=2);
el('candidate').value=reviewed.candidate;
el('query').value=reviewed.id;
el('candidate').dispatchEvent(new Event('input',{bubbles:true}));
const row=Array.from(el('list').querySelectorAll('article')).find(a=>a.querySelector('strong').textContent.startsWith('#'+reviewed.id+' ·'));
check(row && row.querySelector('div').textContent.endsWith('Force unknown'));
check(row.textContent.includes('Unconfirmed station match'));
check(reviewed.date_accepted && row.textContent.includes('(accepted for this report)'));
check(cases.every(c=>c.reports.every(r=>!r.candidate||r.date_accepted===true)));
check(reviewed.publishers.every(host=>row.textContent.includes(host)));
el('candidate').value='no suggestion';render();
check(!Array.from(el('list').querySelectorAll('strong')).some(n=>n.textContent.startsWith('#'+reviewed.id+' ·')));
el('reset').click();check(!el('candidate').value);
for(const clock of [true,false]){
 const timed=cases.filter(c=>c.status==='counted').flatMap(c=>c.reports).find(r=>r.period&&!!r.clock_recorded===clock);
 check(timed && !('tm' in timed));
 el('period').value=timed.period;el('query').value=timed.id;
 el('period').dispatchEvent(new Event('input',{bubbles:true}));
 const source=Array.from(el('list').querySelectorAll('article')).find(a=>a.textContent.startsWith('#'+timed.id+' ·'));
 check(source.textContent.includes('Reported period '+timed.period+' · Clock time '+(clock?'recorded':'unavailable')));
 el('period').value='unknown';render();
 check(!Array.from(el('list').querySelectorAll('article')).some(a=>a.textContent.startsWith('#'+timed.id+' ·')));
 el('reset').click();check(!el('period').value);
}
for(const key of ['any','reported','period','station','force']){
 el('difference').value=key;
 el('difference').dispatchEvent(new Event('input',{bubbles:true}));
 const expected=cases.filter(c=>c.status==='counted'&&(key==='any'?c.differences.length:c.differences.includes(key)));
 check(el('count').textContent.startsWith(expected.length+' cases in view'));
 check(el('list').querySelectorAll('section p').length===Math.min(expected.length,25));
 el('reset').click();check(!el('difference').value);
}
for(const key of ['accepted_dates','unconfirmed_dates']){
 el('difference').value=key;el('difference').dispatchEvent(new Event('input',{bubbles:true}));
 const expected=cases.filter(c=>c.status==='counted'&&c.differences.includes('reported')&&
  (new Set(c.reports.filter(r=>r.date_accepted).map(r=>r.reported)).size>=2)===(key==='accepted_dates'));
 check(el('count').textContent.startsWith(expected.length+' cases in view'));
 el('reset').click();
}
el('coverage').querySelector('summary').click();check(el('coverage').open);
check(el('sources').children.length===Object.keys(info.sources.counts).length);
check(Array.from(el('older').children).reduce((n,r)=>n+Number(r.lastChild.textContent),0)===info.sources.counts['Older headlines']);
for(const source of Object.keys(info.sources.linked)){
 el('status').value='';el('origin').value=source;render();
 const linked=cases.filter(c=>c.reports.some(r=>r.sources.includes(source)));
 check(el('count').textContent.startsWith(linked.length+' cases in view'));
 check(linked.flatMap(c=>c.reports).filter(r=>r.sources.includes(source)).length===info.sources.linked[source]);
 el('reset').click();check(!el('origin').value);
}
document.body.dataset.verified='passed';
"""
with TemporaryDirectory() as folder:
    path = Path(folder) / 'check.html'
    path.write_text(source.replace('</script>', test + '</script>'), encoding='utf-8')
    result = subprocess.run(['google-chrome', '--headless', '--disable-background-networking',
                             '--user-data-dir=' + folder + '/profile', '--dump-dom', path.as_uri()],
                            capture_output=True, timeout=50)
    if result.returncode or b'data-verified="passed"' not in result.stdout:
        raise RuntimeError(f'Browser check did not finish, exit {result.returncode}')
print('::notice title=Explorer browser::Filters, source lookup, case details, paging, empty result, unconfirmed force, publisher evidence and reset passed')
