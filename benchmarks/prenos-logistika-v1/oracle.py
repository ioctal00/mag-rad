"""Compute canonical answers independently of SQL, for both regions together."""
import argparse
import heapq
from collections import Counter, defaultdict
from pathlib import Path

def answers(n):
    totals = {q:Counter() for q in range(1,13)}
    for region in (0,1):
        depot_count = Counter()
        depot_mass = Counter()
        top = defaultdict(list)
        traffic = Counter()
        ids = range(2-region,n+1,2)
        for i in ids:
            carrier, depot, day = (i//7)%29, (i//11)%181, (i//53)%91
            grams = 100 + (i*7919)%25000
            promised = 8+(i//13)%56
            zone = depot%9
            week = day//7
            totals[1][day] += grams
            if grams>10000:
                totals[2][zone] += grams*(3+depot%17)
            last = None
            steps = 2+(i//2)%4
            for t in range(1,steps+1):
                hour = t*(2+i%11)+(i//19)%7
                station = (depot+t*(1+carrier%5))%181
                if hour>promised:
                    totals[3][carrier] += 1
                if last is not None and hour-last>8:
                    totals[8][station] += 1
                traffic[day,station] += 1
                last = hour
            totals[7][carrier] += max(0,last-promised)
            claim = (30+grams//5 if i%7==0 else 0)+(100+grams//8 if i%19==0 else 0)
            if claim:
                totals[4][week] += claim
            else:
                totals[5][depot] += grams
            if steps==5 and i%7:
                totals[6][zone] += 1
            if i%133==0:
                totals[9][depot] += claim
            heapq.heappush(top[depot],(grams,-i))
            if len(top[depot])>10:
                heapq.heappop(top[depot])
            depot_count[depot] += 1
            depot_mass[depot] += grams
        for depot,selected in top.items():
            totals[10][depot] += sum(g for g,_ in selected)
        peaks = Counter()
        for (day,station),count in traffic.items():
            peaks[day] = max(peaks[day],count)
        for day,peak in peaks.items():
            totals[11][day//7] += peak
        for i in ids:
            depot = (i//11)%181
            grams = 100+(i*7919)%25000
            if grams*depot_count[depot]>depot_mass[depot]:
                totals[12][(i//7)%29] += grams
    return totals

if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('n',type=int)
    parser.add_argument('output',type=Path)
    args = parser.parse_args()
    if args.n<=0:
        parser.error('n must be positive')
    args.output.mkdir(parents=True,exist_ok=False)
    for q,values in answers(args.n).items():
        (args.output/f'q{q:02d}.rows').write_text(
            ''.join(f'{k}|{v}\n' for k,v in sorted(values.items())))
