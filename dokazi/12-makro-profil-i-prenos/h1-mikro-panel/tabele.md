# Živi mikro-eksperiment H1/H3

Sačuvana su 33 mjerena izvršenja i tri zagrijavanja. Svaki snimak ima potpun kanonski trag i dijagnostiku svih deset čvorova s nula izgubljenih događaja. Ponavljanja su izvršena serijski s rotiranim redoslijedom unutar bloka. Vrijeme je trajanje korijenskog operatora na GAC-u u ms. Tabele daju medijan [min, max]. Jedna vrijednost označava jednakost sva tri mjerenja.

## A1

| Mjera | LIMIT 3 | LIMIT 1000 |
| --- | ---: | ---: |
| F1.W | 411132 | 509632 |
| F1.Ic | 128 | 32032 |
| F1.Rg | 1 | 1 |
| F1.Eout | 1 | 1 |
| F1.drf | 411132 | 509632 |
| F1.workerFactor | 3211.969 | 15.91 |
| F1.coordinatorFactor | 128 | 32032 |
| F1.filterShare | n/p | n/p |
| F2.N | 2 | 2 |
| F2.mean | 205566 | 254816 |
| F2.max | 205572 | 255216 |
| F2.lb | 0.9999708 | 0.9984327 |
| F2.betweenRegions | 1 | 1 |
| F2.peakWorker | 0.9999708 | 0.9984327 |
| F2.isf | 0.0000292 | 0.0015698 |
| F3.dRep | 0 | 0 |
| F3.dNetwork | 0 | 0 |
| F3.networkShare | n/p | n/p |
| F3.intensity | 0 | 0 |
| F3.dBroadcast | 126 | 28042 |
| F4.total | 146 | 148 |
| F4.totalRows | 1 | 1 |
| F4.bytesPerRow | 146 | 148 |
| F5.gac | 0 | 0 |
| F5.coordinators | 0 | 0 |
| F5.workers | 0 | 206 |
| F5.total | 0 | 206 |
| F6.root | 293.503 [268.767, 299.281] | 428.402 [386.579, 454.33] |
| F6.local | 0 | 0 |
| F3.join | broadcast | broadcast |
| F3.eu.dWorkerWorker | 0 | 0 |
| F3.eu.dWorkerCoordinator | 0 | 0 |
| F3.eu.dLocal | 0 | 0 |
| F3.copy_workers | 2 | 2 |
| F3.bc_availability | observed | observed |
| F2.eu-worker-1 | 205572 | 255216 |
| F2.eu-worker-2 | 205560 | 254416 |
| F2.eu.LB | 0.9999708 | 0.9984327 |
| F2.eu.lbShard | 0.5018309 | 0.6220608 |
| F2.eu.activeShards | 64 | 64 |
| F2.eu.totalShards | 64 | 64 |
| F2.eu.mean | 6423.938 | 7963 |
| F2.eu.max | 12801 | 12801 |
| F2.eu.activeShare | 1 | 1 |
| F6.local.ms | 0 | 0 |
| F6.local.share | 0 | 0 |
| F6.rest:eu.ms | 7.18 [6.504, 7.894] | 8.27 [7.961, 8.275] |
| F6.rest:eu.share | 0.0241995 [0.0239912, 0.0268959] | 0.0193035 [0.0175216, 0.0214069] |
| F6.regional:eu.ms | 285.609 [262.263, 292.101] | 420.132 [378.304, 446.369] |
| F6.regional:eu.share | 0.9758005 [0.9731041, 0.9760088] | 0.9806965 [0.9785931, 0.9824784] |
| F5.gac.share | n/p | 0 |
| F5.coordinators.share | n/p | 0 |
| F5.workers.share | n/p | 1 |
| F4.branches | 1 | 1 |
| F4.Kf | 1 | 1 |
| F4.portals | 1 | 1 |
| F4.Kf_minus_portals | 0 | 0 |
| F1.eu.W | 411132 | 509632 |
| F1.eu.Ic | 128 | 32032 |
| F1.eu.Rg | 1 | 1 |
| F1.eu.drf | 411132 | 509632 |

A1 LIMIT 3 → LIMIT 1000. Rasponi vremena se ne preklapaju. Puni SHA-256 se razlikuje.

## A2

| Mjera | kolocirano | materijalizirano |
| --- | ---: | ---: |
| F1.W | 3410 | 103210 |
| F1.Ic | 1 | 3242 |
| F1.Rg | 1 | 1 |
| F1.Eout | 1 | 1 |
| F1.drf | 3410 | 103210 |
| F1.workerFactor | 3410 | 31.835 |
| F1.coordinatorFactor | 1 | 3242 |
| F1.filterShare | 0.7492188 | 0.7492188 |
| F2.N | 2 | 2 |
| F2.mean | 1705 | 51605 |
| F2.max | 3410 | 53610 |
| F2.lb | 0.5 | 0.9626003 |
| F2.betweenRegions | 1 | 1 |
| F2.peakWorker | 0.5 | 0.9626003 |
| F2.isf | 1 | 0.0388528 |
| F3.dRep | 0 | 0 |
| F3.dNetwork | 0 | 0 |
| F3.networkShare | n/p | n/p |
| F3.intensity | 0 | 0 |
| F3.dBroadcast | n/p | 166962 |
| F4.total | 146 | 146 |
| F4.totalRows | 1 | 1 |
| F4.bytesPerRow | 146 | 146 |
| F5.gac | 0 | 0 |
| F5.coordinators | 0 | 0 |
| F5.workers | 0 | 870 |
| F5.total | 0 | 870 |
| F6.root | 24.392 [23.991, 24.743] | 222.432 [215.818, 264.731] |
| F6.local | 0 | 0 |
| F3.join | colocated | broadcast |
| F3.eu.dWorkerWorker | 0 | 0 |
| F3.eu.dWorkerCoordinator | 0 | 0 |
| F3.eu.dLocal | 0 | 0 |
| F3.copy_workers | 0 | 2 |
| F3.bc_availability | not_applicable | observed |
| F2.eu-worker-1 | 3410 | 53610 |
| F2.eu-worker-2 | 0 | 49600 |
| F2.eu.LB | 0.5 | 0.9626003 |
| F2.eu.lbShard | 1 | 0.6799078 |
| F2.eu.activeShards | 1 | 33 |
| F2.eu.totalShards | 1 | 33 |
| F2.eu.mean | 3410 | 3127.576 |
| F2.eu.max | 3410 | 4600 |
| F2.eu.activeShare | 1 | 1 |
| F6.local.ms | 0 | 0 |
| F6.local.share | 0 | 0 |
| F6.rest:eu.ms | 4.843 [4.213, 5.637] | 6.735 [6.432, 7.354] |
| F6.rest:eu.share | 0.1985368 [0.1702675, 0.2349668] | 0.030281 [0.0242977, 0.0340732] |
| F6.regional:eu.ms | 19.549 [18.354, 20.53] | 215.697 [208.464, 258.299] |
| F6.regional:eu.share | 0.8014632 [0.7650332, 0.8297325] | 0.969719 [0.9659268, 0.9757023] |
| F5.gac.share | n/p | 0 |
| F5.coordinators.share | n/p | 0 |
| F5.workers.share | n/p | 1 |
| F4.branches | 1 | 1 |
| F4.Kf | 1 | 1 |
| F4.portals | 1 | 1 |
| F4.Kf_minus_portals | 0 | 0 |
| F1.eu.W | 3410 | 103210 |
| F1.eu.Ic | 1 | 3242 |
| F1.eu.Rg | 1 | 1 |
| F1.eu.drf | 3410 | 103210 |

A2 kolocirano → materijalizirano. Rasponi vremena se ne preklapaju. Puni SHA-256 je jednak.

## B1

| Mjera | 64 KiB | 1 MiB |
| --- | ---: | ---: |
| F1.W | 131072 | 131072 |
| F1.Ic | 131072 | 131072 |
| F1.Rg | 81920 | 81920 |
| F1.Eout | 1 | 1 |
| F1.drf | 1.6 | 1.6 |
| F1.workerFactor | 1 | 1 |
| F1.coordinatorFactor | 1.6 | 1.6 |
| F1.filterShare | n/p | n/p |
| F2.N | 4 | 4 |
| F2.mean | 32768 | 32768 |
| F2.max | 32768 | 32768 |
| F2.lb | 1 | 1 |
| F2.betweenRegions | 1 | 1 |
| F2.peakWorker | 1 | 1 |
| F2.isf | 0 | 0 |
| F3.dRep | 0 | 0 |
| F3.dNetwork | 0 | 0 |
| F3.networkShare | n/p | n/p |
| F3.intensity | 0 | 0 |
| F3.dBroadcast | n/p | n/p |
| F4.total | 22243233 | 22243233 |
| F4.totalRows | 81920 | 81920 |
| F4.bytesPerRow | 271.524 | 271.524 |
| F5.gac | 18152 [18147, 18167] | 0 |
| F5.coordinators | 3624 | 3624 |
| F5.workers | 5760 | 5760 |
| F5.total | 27536 [27531, 27551] | 9384 |
| F6.root | 1547.112 [1483.746, 1601.349] | 1354.171 [1296.128, 1373.242] |
| F6.local | 152.893 [148.275, 155.377] | 68.99 [64.595, 70.384] |
| F3.join | none | none |
| F3.eu.dWorkerWorker | 0 | 0 |
| F3.eu.dWorkerCoordinator | 0 | 0 |
| F3.eu.dLocal | 0 | 0 |
| F3.us.dWorkerWorker | 0 | 0 |
| F3.us.dWorkerCoordinator | 0 | 0 |
| F3.us.dLocal | 0 | 0 |
| F3.copy_workers | 0 | 0 |
| F3.bc_availability | not_applicable | not_applicable |
| F2.eu-worker-1 | 32768 | 32768 |
| F2.eu-worker-2 | 32768 | 32768 |
| F2.us-worker-1 | 32768 | 32768 |
| F2.us-worker-2 | 32768 | 32768 |
| F2.eu.LB | 1 | 1 |
| F2.eu.lbShard | 1 | 1 |
| F2.eu.activeShards | 8 | 8 |
| F2.eu.totalShards | 8 | 8 |
| F2.eu.mean | 8192 | 8192 |
| F2.eu.max | 8192 | 8192 |
| F2.eu.activeShare | 1 | 1 |
| F2.us.LB | 1 | 1 |
| F2.us.lbShard | 1 | 1 |
| F2.us.activeShards | 8 | 8 |
| F2.us.totalShards | 8 | 8 |
| F2.us.mean | 8192 | 8192 |
| F2.us.max | 8192 | 8192 |
| F2.us.activeShare | 1 | 1 |
| F6.local.ms | 152.893 [148.275, 155.377] | 68.99 [64.595, 70.384] |
| F6.local.share | 0.0988248 [0.0970288, 0.0999329] | 0.0509463 [0.0498369, 0.0512539] |
| F6.rest:eu.ms | 88.883 [80.673, 91.674] | 88.134 [83.698, 89.385] |
| F6.rest:eu.share | 0.0555054 [0.052144, 0.0617852] | 0.0650903 [0.0618079, 0.0679983] |
| F6.rest:us.ms | 218.429 [211.627, 227.493] | 204.399 [202.398, 208.986] |
| F6.rest:us.share | 0.1411847 [0.1321555, 0.1533234] | 0.1543274 [0.1488438, 0.1561558] |
| F6.regional:eu.ms | 818.535 [801.322, 862.346] | 763.748 [740.598, 810.286] |
| F6.regional:eu.share | 0.5385119 [0.5290731, 0.5400672] | 0.5713923 [0.5639964, 0.5900535] |
| F6.regional:us.ms | 276.582 [214.982, 283.116] | 200.403 [198.788, 228.749] |
| F6.regional:us.share | 0.1767984 [0.1448914, 0.1787733] | 0.1546168 [0.1447585, 0.1689221] |
| F5.gac.share | 0.6592098 [0.6591479, 0.6593953] | 0 |
| F5.coordinators.share | 0.1316095 [0.1315379, 0.1316334] | 0.3861893 |
| F5.workers.share | 0.2091807 [0.2090668, 0.2092187] | 0.6138107 |
| F4.branches | 2 | 2 |
| F4.Kf | 322 | 322 |
| F4.portals | 2 | 2 |
| F4.Kf_minus_portals | 320 | 320 |
| F1.eu.W | 65536 | 65536 |
| F1.eu.Ic | 65536 | 65536 |
| F1.eu.Rg | 16384 | 16384 |
| F1.eu.drf | 4 | 4 |
| F1.us.W | 65536 | 65536 |
| F1.us.Ic | 65536 | 65536 |
| F1.us.Rg | 65536 | 65536 |
| F1.us.drf | 1 | 1 |

B1 64 KiB → 1 MiB. Rasponi vremena se ne preklapaju. Puni SHA-256 se razlikuje.

## B2

| Mjera | GAC | workeri | koordinator |
| --- | ---: | ---: | ---: |
| F1.W | 32768 | 32768 | 32768 |
| F1.Ic | 32768 | 8 | 32768 |
| F1.Rg | 32768 | 8 | 8 |
| F1.Eout | 1 | 1 | 1 |
| F1.drf | 1 | 4096 | 4096 |
| F1.workerFactor | 1 | 4096 | 1 |
| F1.coordinatorFactor | 1 | 1 | 4096 |
| F1.filterShare | n/p | n/p | n/p |
| F2.N | 2 | 2 | 2 |
| F2.mean | 16384 | 16384 | 16384 |
| F2.max | 16384 | 16384 | 16384 |
| F2.lb | 1 | 1 | 1 |
| F2.betweenRegions | 1 | 1 | 1 |
| F2.peakWorker | 1 | 1 | 1 |
| F2.isf | 0 | 0 | 0 |
| F3.dRep | 0 | 0 | 0 |
| F3.dNetwork | 0 | 0 | 0 |
| F3.networkShare | n/p | n/p | n/p |
| F3.intensity | 0 | 0 | 0 |
| F3.dBroadcast | n/p | n/p | n/p |
| F4.total | 6220342 | 457 | 457 |
| F4.totalRows | 32768 | 8 | 8 |
| F4.bytesPerRow | 189.83 | 57.125 | 57.125 |
| F5.gac | 3119 | 0 | 0 |
| F5.coordinators | 760 | 0 | 4776 |
| F5.workers | 0 | 1736 | 0 |
| F5.total | 3879 | 1736 | 4776 |
| F6.root | 294.816 [292.971, 330.133] | 96.372 [95.255, 150.657] | 377.949 [375.251, 379.346] |
| F6.local | 40.539 [39.813, 45.558] | 0.031 [0.03, 0.032] | 0.03 [0.025, 0.032] |
| F3.join | gac | colocated | coordinator |
| F3.eu.dWorkerWorker | 0 | 0 | 0 |
| F3.eu.dWorkerCoordinator | 0 | 0 | 0 |
| F3.eu.dLocal | 0 | 0 | 0 |
| F3.copy_workers | 0 | 0 | 0 |
| F3.bc_availability | not_applicable | not_applicable | not_applicable |
| F2.eu-worker-1 | 16384 | 16384 | 16384 |
| F2.eu-worker-2 | 16384 | 16384 | 16384 |
| F2.eu.LB | 1 | 1 | 1 |
| F2.eu.lbShard | 1 | 1 | 1 |
| F2.eu.activeShards | 16 | 8 | 16 |
| F2.eu.totalShards | 16 | 8 | 16 |
| F2.eu.mean | 2048 | 4096 | 2048 |
| F2.eu.max | 2048 | 4096 | 2048 |
| F2.eu.activeShare | 1 | 1 | 1 |
| F6.local.ms | 40.539 [39.813, 45.558] | 0.031 [0.03, 0.032] | 0.03 [0.025, 0.032] |
| F6.local.share | 0.1375061 [0.1205969, 0.1555034] | 0.0003254 [0.0001991, 0.000332] | 0.0000799 [0.0000661, 0.0000844] |
| F6.rest:eu.ms | 121.443 [117.029, 123.178] | 6.544 [5.043, 7.089] | 5.414 [4.988, 6.369] |
| F6.rest:eu.share | 0.3994555 [0.3731168, 0.4119287] | 0.0529451 [0.0470562, 0.0679] | 0.0143249 [0.0131479, 0.0169715] |
| F6.regional:eu.ms | 132.834 [130.384, 167.142] | 90.181 [89.796, 143.538] | 372.51 [368.852, 374.326] |
| F6.regional:eu.share | 0.4505652 [0.4450411, 0.5062863] | 0.9467295 [0.9317679, 0.9527447] | 0.9856089 [0.9829486, 0.9867677] |
| F5.gac.share | 0.8040732 | 0 | 0 |
| F5.coordinators.share | 0.1959268 | 0 | 1 |
| F5.workers.share | 0 | 1 | 0 |
| F4.branches | 2 | 1 | 1 |
| F4.Kf | 130 | 1 | 1 |
| F4.portals | 2 | 1 | 1 |
| F4.Kf_minus_portals | 128 | 0 | 0 |
| F1.eu.W | 32768 | 32768 | 32768 |
| F1.eu.Ic | 32768 | 8 | 32768 |
| F1.eu.Rg | 32768 | 8 | 8 |
| F1.eu.drf | 1 | 4096 | 4096 |

B2 GAC → workeri. Rasponi vremena se ne preklapaju. Puni SHA-256 je jednak.

B2 GAC → koordinator. Rasponi vremena se ne preklapaju. Puni SHA-256 je jednak.

B2 workeri → koordinator. Rasponi vremena se ne preklapaju. Puni SHA-256 je jednak.

## B3

| Mjera | lokalnost 1 | lokalnost 2 |
| --- | ---: | ---: |
| F1.W | 768 | 768 |
| F1.Ic | 40 | 40 |
| F1.Rg | 16 | 16 |
| F1.Eout | 1 | 1 |
| F1.drf | 48 | 48 |
| F1.workerFactor | 19.2 | 19.2 |
| F1.coordinatorFactor | 2.5 | 2.5 |
| F1.filterShare | n/p | n/p |
| F2.N | 4 | 4 |
| F2.mean | 192 | 192 |
| F2.max | 288 | 288 |
| F2.lb | 0.6666667 | 0.6666667 |
| F2.betweenRegions | 1 | 1 |
| F2.peakWorker | 0.6666667 | 0.6666667 |
| F2.isf | 0.1666667 | 0.1666667 |
| F3.dRep | 0 | 0 |
| F3.dNetwork | 0 | 0 |
| F3.networkShare | n/p | n/p |
| F3.intensity | 0 | 0 |
| F3.dBroadcast | n/p | n/p |
| F4.total | 506 | 506 |
| F4.totalRows | 16 | 16 |
| F4.bytesPerRow | 31.625 | 31.625 |
| F5.gac | 0 | 0 |
| F5.coordinators | 0 | 0 |
| F5.workers | 0 | 0 |
| F5.total | 0 | 0 |
| F6.root | 119.399 [115.138, 139.366] | 136.672 [127.041, 143.907] |
| F6.local | 0.039 [0.031, 0.042] | 0.045 [0.042, 0.061] |
| F3.join | none | none |
| F3.eu.dWorkerWorker | 0 | 0 |
| F3.eu.dWorkerCoordinator | 0 | 0 |
| F3.eu.dLocal | 0 | 0 |
| F3.us.dWorkerWorker | 0 | 0 |
| F3.us.dWorkerCoordinator | 0 | 0 |
| F3.us.dLocal | 0 | 0 |
| F3.copy_workers | 0 | 0 |
| F3.bc_availability | not_applicable | not_applicable |
| F2.eu-worker-1 | 96 | 288 |
| F2.eu-worker-2 | 288 | 96 |
| F2.us-worker-1 | 256 | 256 |
| F2.us-worker-2 | 128 | 128 |
| F2.eu.LB | 0.6666667 | 0.6666667 |
| F2.eu.lbShard | 0.3333333 | 0.3333333 |
| F2.eu.activeShards | 4 | 4 |
| F2.eu.totalShards | 8 | 8 |
| F2.eu.mean | 48 | 48 |
| F2.eu.max | 144 | 144 |
| F2.eu.activeShare | 0.5 | 0.5 |
| F2.us.LB | 0.75 | 0.75 |
| F2.us.lbShard | 0.375 | 0.375 |
| F2.us.activeShards | 4 | 4 |
| F2.us.totalShards | 8 | 8 |
| F2.us.mean | 48 | 48 |
| F2.us.max | 128 | 128 |
| F2.us.activeShare | 0.5 | 0.5 |
| F6.local.ms | 0.039 [0.031, 0.042] | 0.045 [0.042, 0.061] |
| F6.local.share | 0.0002798 [0.0002596, 0.0003648] | 0.0003127 [0.0003073, 0.0004802] |
| F6.rest:eu.ms | 4.917 [4.224, 5.376] | 4.231 [4.211, 5.336] |
| F6.rest:eu.share | 0.0353744 [0.0352805, 0.0466953] | 0.0333063 [0.0308084, 0.0370778] |
| F6.rest:us.ms | 3.983 [3.697, 4.817] | 3.947 [3.746, 4.078] |
| F6.rest:us.share | 0.0321135 [0.0285791, 0.040343] | 0.0288778 [0.0283378, 0.0294892] |
| F6.regional:eu.ms | 59.431 [58.852, 69.302] | 72.524 [66.899, 73.057] |
| F6.regional:eu.share | 0.497754 [0.4972669, 0.5111397] | 0.5265917 [0.5076698, 0.5306453] |
| F6.regional:us.ms | 50.896 [47.171, 61.125] | 55.948 [52.104, 61.391] |
| F6.regional:us.share | 0.426269 [0.4096868, 0.4385937] | 0.4101326 [0.4093612, 0.4266019] |
| F5.gac.share | n/p | n/p |
| F5.coordinators.share | n/p | n/p |
| F5.workers.share | n/p | n/p |
| F4.branches | 2 | 2 |
| F4.Kf | 2 | 2 |
| F4.portals | 2 | 2 |
| F4.Kf_minus_portals | 0 | 0 |
| F1.eu.W | 384 | 384 |
| F1.eu.Ic | 32 | 8 |
| F1.eu.Rg | 8 | 8 |
| F1.eu.drf | 48 | 48 |
| F1.us.W | 384 | 384 |
| F1.us.Ic | 8 | 32 |
| F1.us.Rg | 8 | 8 |
| F1.us.drf | 48 | 48 |

B3 lokalnost 1 → lokalnost 2. Rasponi vremena se preklapaju. Puni SHA-256 je jednak.

## Tumačenje i provjere

A1 mijenja kardinalnost rezultata. Za A2 oba oblika daju 3210. Svaka kopija broadcasta računa se jednom po ciljnom workeru. Odsustvo faze označeno je sa n/p.

B1 vraća pet kolona podataka i dvije dijagnostičke kolone (work_mem i hash_mem_multiplier). Svih šest povratnih vrijednosti projekcije na prvih pet kolona imaju jednak SHA-256. Puni SHA-256 razlikuje se između profila zbog izričito zatraženog SQL-a v2. B2 i B3 imaju jednak puni SHA-256 unutar poređenja.

F1 prikazuje emisije baznih skenova W, izlaz zadataka Ic, izlaz koordinatora Rg i izlaz GAC-a Eout. F2 koristi fizičke workere adresiranih regiona. Za prazan worker u kolociranom A2 potvrđeni su uloga i endpoint iz istog panela i topologije. Nivo 4 grupiše zadatke po fizičkim shardovima baznih skenova, uključujući izvršene prazne zadatke. Identiteti shardova u B3 pripadaju različitim tabelama pa se poredi raspodjela.

F3 daje bajtove saradnje i klasu spajanja. F4 daje FDW bajtove, redove i broj FETCH poziva i portala. F5 daje privremeni upis u blokovima. Udjeli su u [0,1], a delta_pp je razlika u procentnim poenima. F6 razlaže korijensko vrijeme na GAC lokalno, regionalne segmente i ostatak. Medijani pojedinačnih komponenti mogu dolaziti iz različitih ponavljanja.

Za svaki par sazetak.json sadrži numeričke razlike medijana i faktore. Za svako stanje sadrži sva tri profila, medijan i raspon, identitet reprezentativnog snimka te statistike po regionu, grani, workeru i shardu. Svaki runs/<stanje>-<ponavljanje>/ sadrži capture.tar.gz, trace.json, result.json, macro.json i kontrolne sume. warmups/ koristi isti format.

Baseline i postflight odgovaraju na svih deset čvorova za sheme, postavke, servise, verzije, vrijeme starta PostgreSQL-a, mrežne rute, ciljeve i stanje privatnog kontrolera. Privatni port je zatvoren i privremeni direktorij uklonjen nakon provjere arhiva. Provjeru definišu common.py i live.py. Reprodukcija obračuna iz lokalnih arhiva koristi node extract.cjs pa python3 summarize.py.
