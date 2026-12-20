"""Allocate disjoint six-report cohorts from a pinned copy of production news readings."""
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from functools import lru_cache


# Fixed before observations 21–28. Never included in the model input.
# No complete dates survive redaction in these cohorts.
REFERENCE = {
    '17l4utx,17lrkyn,17s2hgl,17tmf1e,17w3dz5,1803n8i': 'new_incident,new_incident,new_incident,new_incident,arrest,hold',
    'nht1qj,nil2c2,nj9pvu,nlqzk1,nmtd28,nrju7j': 'new_incident,new_incident,none,new_incident,new_incident,new_incident',
    'nsvge2,nwbyjz,nykbbf,nzjhc4,o0d3mn,o3bcpc': 'new_incident,new_incident,hold,new_incident,none,new_incident',
    'o7zwj6,of3w5a,ofrn8i,ogbtjx,oiiph5,oiyo7f': 'hold,new_incident,new_incident,new_incident,round_up,new_incident',
    '182ek46,186eay4,18c1tmu,18dakdd,18e5375,18e9aub': 'new_incident,new_incident,new_incident,hold,new_incident,new_incident',
    'okoxh,olshow,ooojoa,orcesi,ow4lnd,p2lzuz': 'new_incident,new_incident,other_development,hold,new_incident,new_incident',
    'p5i1y0,p5njlr,p779fw,p7de4f,pd1gi,peqyp9': 'new_incident,hold,none,hold,new_incident,new_incident',
    'piwys1,pjdx7v,pk6t62,pr2fxz,ptciv6,ptv5ao': 'new_incident,new_incident,new_incident,new_incident,new_incident,hold',
    '18eyusm,18eyvul,18f3xw3,18gykjw,18htu4n,18hwev': 'new_incident,new_incident,new_incident,new_incident,hold,new_incident',
    'pzbdjh,q0k508,q1i78m,q5gevi,q63hyd,q7pdgq': 'new_incident,new_incident,other_development,new_incident,none,new_incident',
    'qb25oq,qcl03e,qf4tbx,qfpzio,qg1b41,qgno5t': 'new_incident,new_incident,new_incident,hold,other_development,hold',
    'qm4d37,qoxapo,qspkge,qt7lsy,qvpzbp,qx065i': 'new_incident,none,new_incident,hold,new_incident,none',
    '18q5nqa,18qdao7,18uu40h,18ww9xe,18yyo9y,190jbyo': 'new_incident,new_incident,hold,new_incident,new_incident,hold',
    'qxyfx9,qycf7a,1y559ol,r9767w,ra3bd8,rdvdq5': 'new_incident,new_incident,new_incident,new_incident,hold,hold',
    'rf38jg,rhvqaq,rhycj1,rj3ay3,rk1fvy,rk1u9d': 'new_incident,new_incident,round_up,new_incident,new_incident,new_incident',
    'rm772v,ruu6js,rwzu1o,rxwxp3,rztdpe,s0w4bb': 'new_incident,other_development,new_incident,new_incident,new_incident,new_incident',
    '1931jsi,195b37c,197z1ce,19a83or,19af9m5,19dm0ku': 'hold,new_incident,new_incident,hold,hold,hold',
    's15dnq,s3rg43,s6z1ca,s70bxi,sa6o8r,sb8ruk': 'new_incident,new_incident,none,round_up,new_incident,other_development',
    'sbo8t5,scweog,sdna9y,siz99c,skbs68,sl9opg': 'hold,new_incident,new_incident,new_incident,new_incident,new_incident',
    'slq4lu,sr9ug2,srv9b6,svjvha,sw0itv,sw6wrn': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '19glzl7,19ig5gu,19o28wf,19qyaqb,19r9heb,19s0d39': 'none,new_incident,new_incident,new_incident,new_incident,new_incident',
    'sxuvze,t3f1eb,t3nswm,t52g10,t7fyfv,t93f8c': 'new_incident,other_development,new_incident,other_development,new_incident,new_incident',
    't9rweb,taq848,tj6yn2,tjeenv,tl02af,tlfrhe': 'new_incident,new_incident,new_incident,hold,new_incident,new_incident',
    'tn7ned,tpukkf,tvsbpw,twn4qh,twyzc6,ty0j2v': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '19ux0d4,1a2gtco,1a31xp0,1a39vnl,1aapw4s,1abzmzo': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    'tycn7b,u45qav,u5kxye,ubyx7x,udh0fi,ueuz3q': 'new_incident,new_incident,hold,new_incident,new_incident,new_incident',
    'ufc2t7,ugiwsw,ui7t3l,uizdxa,um3kfh,uq10u4': 'new_incident,new_incident,new_incident,new_incident,new_incident,other_development',
    'utri5,utxu1s,uwvqg3,v0wf2j,v6gbk8,vafylb': 'new_incident,new_incident,none,hold,arrest_multiple,new_incident',
    '1ak2ae,1apbcnj,1asm242,1auv9ir,1awk4y7,1axc0pq': 'new_incident,new_incident,round_up,new_incident,new_incident,round_up',
    'vcpmqy,veqlnd,vh4k50,vhipzq,vir07u,vjgnu7': 'new_incident,new_incident,new_incident,new_incident,round_up,new_incident',
    'vjnwp8,vjrj2j,vmp5cp,vvqseg,vvyn6f,vwbgth': 'new_incident,round_up,new_incident,other_development,new_incident,new_incident',
    'w0akre,w1fc4j,w3dqlv,w76219,w7u9h2,w9oacr': 'hold,new_incident,new_incident,court_or_bail,new_incident,new_incident',
    '1axhha6,1b8p0g6,1bc5efp,1bcze4f,1beq1lf,1bftfez': 'new_incident,none,new_incident,none,new_incident,other_development',
    'wfl8sv,wg7vpw,widt88,wjqe2r,wju535,wmil58': 'round_up,new_incident,new_incident,new_incident,new_incident,new_incident',
    'wmw9yq,wopqnm,wos6x,wsctp0,x5b24,x6stql': 'new_incident,new_incident,hold,new_incident,new_incident,new_incident',
    'x93ewq,xboani,xd8xv8,xe5rzv,xfzb0g,xgmr01': 'new_incident,round_up,other_development,new_incident,new_incident,new_incident',
    '1bg161w,1bkstp3,1bkvd3x,1bm1q9z,1bnwyv9,1bq08k3': 'new_incident,new_incident,new_incident,none,new_incident,round_up',
    'xk9t5i,xmtni,xo2hea,xqmbd8,xqvpy3,xso6fl': 'none,new_incident,new_incident,other_development,new_incident,round_up',
    'xspfdn,xvb7vc,xvjznf,xvk4ra,xxhjr6,xy4tof': 'new_incident,new_incident,other_development,other_development,new_incident,other_development',
    'y0mrxd,y58qky,y5wv1h,y6en5i,yc2fmq,ye7yqu': 'new_incident,new_incident,new_incident,hold,round_up,new_incident',
    '1brlsct,1brrpr,1bs7ip8,1bsb93s,1bwnvzx,1bx0kgx': 'new_incident,new_incident,new_incident,new_incident,other_development,new_incident',
    'yj3k62,yk988b,ykl12u,ylypzi,ynleuf,yrtwqs': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    'ysfezl,ysi8uj,ytv5pi,yu3qwg,ywfgzx,yys466': 'new_incident,other_development,court_or_bail,new_incident,new_incident,new_incident',
    'yz42n5,yzrm6d,yzy3ht,z4d4ne,z54ejz,z5r7f3': 'new_incident,new_incident,hold,hold,new_incident,new_incident',
    '1y3q1g3,1y1m8yp,1y05twx,1xxyz72,1xwxpdw,1xwidup': 'other_development,new_incident,new_incident,new_incident,hold,new_incident',
    '1xw8795,1xvf4w5,1xq5u9q,1xpm9fz,1xodxnr,1xnpdc': 'round_up,new_incident,hold,hold,new_incident,other_development',
    '1xmm7a,1xmg307,1xeb0tl,1xe5eyx,1xduzo0,1xd8lic': 'new_incident,arrest,new_incident,other_development,new_incident,new_incident',
    '1xbnuep,1xaebkk,1x4r685,1x4ep45,1x2eb9i,1wyj1t': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1wq13o5,1wpn18u,1wowagq,1wi9asa,1wgwsyo,1wcxmst': 'new_incident,new_incident,new_incident,new_incident,arrest,new_incident',
    '1wcbtgw,1wahaw0,1w95cly,1w7g63g,1w5ugbd,1w5phn1': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1w4xd2b,1w4e4bb,1w45lc3,1w1ulp,1vyflqf,1vqetfp': 'new_incident,other_development,new_incident,other_development,other_development,new_incident',
    '1vovjsu,1vol73b,1vjfvly,1vjb5fz,1vj41uv,1vhtkyn': 'new_incident,new_incident,new_incident,hold,new_incident,new_incident',
    '1vgfzct,1ve0jpq,1vc9gwo,1v5nrm9,1uzmsn4,1uyv73u': 'new_incident,hold,new_incident,new_incident,other_development,other_development',
    '1uxj4j0,1uwxnps,1uvjc5q,1uppg6y,1ukeykm,1uiescn': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1uhj4iw,1ug75nh,1udpfxv,1ub8edu,1u9qiti,1u7reho': 'none,new_incident,other_development,new_incident,new_incident,new_incident',
    '1u6qbt5,1u58f82,1u570xj,1u1tqqb,1tzb38,1ty51by': 'new_incident,new_incident,round_up,new_incident,other_development,new_incident',
    '1tww7hb,1ttqevq,1tqym1t,1tqol7m,1tp0lag,1tj0h1v': 'new_incident,new_incident,new_incident,hold,none,new_incident',
    '1thyhtu,1tb6nbt,1t9k4cz,1t7j3hc,1t7dz78,1t2zp3z': 'new_incident,round_up,new_incident,new_incident,new_incident,new_incident',
    '1t1xspb,1t1jetq,1t0nib4,1szb0d1,1sz7rqo,1syupv9': 'new_incident,new_incident,new_incident,new_incident,hold,other_development',
    '1sy8z00,1sx7bwm,1svnmnv,1suudg2,1sryvib,1spb2y0': 'other_development,new_incident,none,new_incident,new_incident,new_incident',
    '1sn4z0h,1sgn2tj,1sgk6c7,1se5ap,1sdx4je,1sdq6co': 'new_incident,none,new_incident,new_incident,hold,new_incident',
    '1sdeq4f,1sayxwv,1s74bwz,1s5fyjr,1s4sc7p,1s3xky7': 'new_incident,hold,new_incident,new_incident,new_incident,new_incident',
    '1s3lces,1ruz7a1,1rnk7uf,1rm7iyl,1rk24ri,1rjlcy6': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1rad2lm,1raa50p,1ra57vo,1r7u21m,1r4w3w7,1r4j93l': 'new_incident,new_incident,new_incident,new_incident,hold,new_incident',
    '1r0lywp,1qxckhz,1qu0apo,1qlc2mk,1qka5ud,1qhhvg0': 'new_incident,new_incident,other_development,new_incident,new_incident,new_incident',
    '1qh3be,1qgbmex,1qectsw,1qdq8cr,1qcps3w,1q8g4wd': 'other_development,new_incident,new_incident,new_incident,new_incident,hold',
    '1q7chaa,1q401yl,1q2bhd0,1pzbfey,1pxzqpb,1pwvv82': 'other_development,hold,new_incident,hold,new_incident,new_incident',
    '1pwtccx,1pnzuxl,1pkqway,1pj7y87,1pivurx,1ph7ahb': 'new_incident,new_incident,new_incident,new_incident,new_incident,hold',
    '1pf3hz5,1pejnjl,1pc8qfp,1p99ip2,1p85eci,1p7l4p8': 'new_incident,hold,new_incident,new_incident,new_incident,new_incident',
    '1p3svvr,1owvrjc,1ovrmjy,1ot4vs9,1orxabk,1oqh160': 'round_up,new_incident,other_development,new_incident,new_incident,other_development',
    '1oqevwv,1ooofo9,1olvezs,1oluzhv,1ogwplu,1ocmooc': 'hold,new_incident,new_incident,none,new_incident,new_incident',
    '1ob8r89,1oaab1b,1o97uvm,1o3985z,1o0worf,1o02aup': 'new_incident,other_development,new_incident,new_incident,new_incident,new_incident',
    '1noucyt,1nnmw3b,1nn8dd1,1nml43m,1nlwb7o,1nktb7r': 'new_incident,new_incident,round_up,new_incident,new_incident,hold',
    '1nknjzb,1niapum,1ngmaqb,1ncyz9r,1ncv9tn,1nbr0ae': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1n45fqo,1n39lzj,1n24pl0,1n13ekw,1mxyr84,1mvoegj': 'new_incident,new_incident,new_incident,other_development,new_incident,new_incident',
    '1mu0xtd,1mqhajt,1mh1bya,1mfpqld,1mbcknu,1mb5nxs': 'new_incident,new_incident,new_incident,new_incident,hold,new_incident',
    '1madm2t,1m5buag,1m2r9ng,1m2btw4,1m2bfcr,1lzgypb': 'new_incident,new_incident,hold,hold,round_up,new_incident',
    '1lz5j2w,1lysxls,1lyovd0,1lwn0of,1lshu9i,1lrdvrm': 'hold,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1ljnmrv,1ljglbn,1liemvi,1ldnhvz,1lbq4uf,1lax94p': 'new_incident,court_or_bail,new_incident,new_incident,hold,other_development',
    '1l8pd3x,1l6cgeb,1kq5evf,1kn7ucr,1klo8fi,1kl3elk': 'hold,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1kijxv8,1kep81d,1kcc3e1,1kbdp7w,1ka7erp,1k378a0': 'new_incident,hold,hold,new_incident,new_incident,new_incident',
    '1k34epa,1k2ll7w,1k0yv1g,1jyiuy3,1jrs3wt,1joi3ub': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1jjxlm6,1jjlobi,1jjliy7,1jh2od9,1jfujfj,1jea91l': 'new_incident,round_up,new_incident,new_incident,new_incident,new_incident',
    '1je9p0o,1jasl58,1j8t94r,1j4rg6g,1j0exbs,1iwvz6g': 'new_incident,new_incident,new_incident,new_incident,new_incident,hold',
    '1ithoq5,1it6ncd,1iqqo31,1ipvolq,1infhxp,1ind638': 'hold,new_incident,new_incident,other_development,new_incident,other_development',
    '1im1250,1iky5ss,1ikotrq,1iixsqq,1idjcbu,1i8s2q2': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1i6udux,1i6p2bv,1i2eyxd,1hykroz,1hxnz76,1hu4nj9': 'none,new_incident,other_development,new_incident,new_incident,new_incident',
    '1htii4i,1ht34zc,1hsh5r5,1hs6pte,1hpytcy,1hl0t9q': 'other_development,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1hjl0wz,1hgchl,1hdnlyp,1h9xxke,1h8qo0d,1h8a7bf': 'new_incident,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1h6bzlh,1h5dpf5,1h46fho,1h04qr0,1gznlds,1gx9pz2': 'none,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1gwnq3a,1gruocf,1gqpwk3,1gpphxb,1goz5m3,1gms5lz': 'new_incident,new_incident,new_incident,new_incident,other_development,new_incident',
    '1gmg2x3,1gkqx8j,1gk9xk5,1gjhcbc,1ghlszd,1ggttxn': 'new_incident,new_incident,new_incident,other_development,new_incident,none',
    '1gg0xp7,1g7xdu0,1g6pz7k,1g38oiu,1g35d6t,1fxnydo': 'new_incident,new_incident,round_up,new_incident,new_incident,new_incident',
    '1fxfc4h,1fwxfl3,1fwv7ef,1fspuja,1fnvozk,1flnf9c': 'new_incident,new_incident,new_incident,new_incident,new_incident,other_development',
    '1fkxdw2,1fkrwmv,1fbmsfw,1fb8fa4,1f8z2hb,1f5fou1': 'hold,new_incident,new_incident,new_incident,none,new_incident',
    '1f1w599,1f0qd69,1ezd4vd,1ez65z8,1eu8qvf,1ens1ge': 'new_incident,court_or_bail,new_incident,new_incident,new_incident,hold',
    '1en1bkb,1emf8nt,1elkto5,1eifg6s,1ehy5ug,1eh7lco': 'new_incident,new_incident,new_incident,new_incident,hold,new_incident',
    '1eh4tel,1eeigfr,1edyqqk,1ec4s8l,1ea7b6f,1e5li61': 'new_incident,arrest,new_incident,new_incident,new_incident,new_incident',
    '1e43kcr,1e2os7,1e2n0j7,1dyetbd,1dxqjh1,1dxkd7w': 'new_incident,hold,new_incident,new_incident,new_incident,new_incident',
    '1dweer1,1dwboov,1dulb6s,1dtrhj8,1ds6x0b,1dr76b6': 'none,new_incident,hold,hold,other_development,other_development',
    '1dqwsst,1dpn1dh,1dkq55e,1diexkh,1ddcn55,1d9dahr': 'hold,new_incident,new_incident,new_incident,new_incident,new_incident',
    '1d7ve0w,1d74667,1d6huo7,1d4oxum,1d40vwj,1d0hk2l': 'new_incident,hold,new_incident,new_incident,new_incident,new_incident',
    '1d011fz,1cwy90i,1cwxpcb,1cwll7,1co2m4z,1cmp6k5': 'other_development,new_incident,hold,hold,other_development,new_incident',
    '1cm9cy,1chjbpc,1cfxo4w,1caa2nl,1ca995,1c8yolf': 'new_incident,none,new_incident,new_incident,new_incident,new_incident',
}


def score_batch(batch, stages, days):
    labels = REFERENCE.get(','.join(key for key, _ in batch))
    if (not labels or len(labels.split(',')) != len(batch)
            or len(stages) != len(batch) or len(days) != len(batch)):
        return 'accuracy unscored'
    pairs = [(actual, expected) for actual, expected in zip(stages, labels.split(','))
             if expected != 'hold']
    correct = sum(actual == expected for actual, expected in pairs)
    withheld = sum(day == 'unknown' for day in days)
    # Report the denominators even for one-sided samples. Exclude ambiguous labels
    # from the baseline and distinguish non-incidents from actual follow-ups.
    new = [(a, e) for a, e in pairs if e == 'new_incident']
    follow = [(a, e) for a, e in pairs if e not in ('new_incident', 'none', 'round_up')]
    roundups = [(a, e) for a, e in pairs if e == 'round_up']
    false_new = sum(a == 'new_incident' and e != 'new_incident' for a, e in pairs)
    neither = [(a, e) for a, e in pairs if e == 'none']
    def ratio(group):
        return f'{sum(a == e for a, e in group)}/{len(group)}' if group else 'unobserved'
    return (f'stages={correct}/{len(pairs)}, held={len(batch)-len(pairs)}, '
            f'unknown dates withheld={withheld}/{len(days)}, always-new={len(new)}/{len(pairs)}, '
            f'new={ratio(new)}, follow-up={ratio(follow)}, roundup={ratio(roundups)}, '
            f'non-incident={ratio(neither)}, false-new={false_new}')


@lru_cache(maxsize=1)
def ordered_reports():
    return snapshot_reports('0c9847a217587007889acd0e115e39c94c4db844')


def snapshot_reports(snapshot):
    raw = subprocess.check_output(['git', 'show', f'{snapshot}:data/incidents.json'])
    reports = {}
    for report in json.loads(raw):
        if report.get('c') not in {'accident', 'fire'}:
            continue
        summary = (report.get('L') or {}).get('s') or ''
        if not summary.isascii() or not 50 <= len(summary) <= 800:
            continue
        if re.search(r'child|minor|student|juvenile|rape|sexual|molest|girl|boy|school', summary, re.I):
            continue
        # Remove capitalised tokens, including personal and place names. Keep only the account of the event.
        summary = re.sub(r"\b[A-Z][\w'.-]*", '[redacted]', summary)
        reports[report['id']] = summary
    return sorted(reports.items())


@lru_cache(maxsize=1)
def distinct_schedule():
    ordered = ordered_reports()
    midpoint = len(ordered) // 12 * 6
    # Preserve the first 20 allocations. Reserve the end of the first half
    # for replacements, beyond all shared batches the second half supports.
    windows = min(midpoint // 6, (len(ordered) - midpoint) // 18)
    reserve = iter(reversed(ordered[windows * 6:midpoint]))
    seen = set()
    schedule = {}
    for index in range(windows):
        for offset in range(4):
            start = index * 6 if not offset else midpoint + index * 18 + (offset - 1) * 6
            batch = []
            for item in ordered[start:start+6]:
                while True:
                    text = ' '.join(item[1].casefold().split())
                    if index < 20 or text not in seen:
                        break
                    item = next(reserve, None)
                    if item is None:
                        raise ValueError('No distinct replacement reports')
                seen.add(text)
                batch.append(item)
            schedule[index, offset] = batch
    # After the original four-batch slots, use the remaining disjoint reserve.
    # Only allocate whole observations. Previously selected IDs never move.
    unused = []
    for item in reserve:
        text = ' '.join(item[1].casefold().split())
        if text not in seen:
            seen.add(text)
            unused.append(item)
    for slot in range(len(unused) // 24):
        for offset in range(4):
            pos = slot * 24 + offset * 6
            schedule[windows + slot, offset] = unused[pos:pos + 6]
    return schedule


def select_batch(extra=0):
    # GitHub run numbers are stable across retries and advance once per workflow run.
    start = (int(os.environ['GITHUB_RUN_NUMBER']) - int(os.environ['PHASE_A_FIRST_RUN'])) * 6
    ordered = ordered_reports()
    midpoint = len(ordered) // 12 * 6
    if start >= 120:
        selected = distinct_schedule().get((start // 6, extra), [])
    elif extra:
        start = midpoint + start * 3 + (extra - 1) * 6
        selected = ordered[start:start + 6]
    else:
        selected = ordered[start:start + 6]
    if start < 0 or len(selected) != 6 or (not extra and start + 6 > midpoint):
        raise ValueError('No unused six-report cohort at this offset')
    print('::notice title=Phase A cohort::' + datetime.now(timezone.utc).isoformat()
          + ' ' + ','.join(key for key, _ in selected))
    return selected
