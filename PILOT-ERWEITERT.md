# Erweiterter Audio-Pilot

## Ursachen der schwachen Silbenanker

Die ursprüngliche Liedbewertung multiplizierte den CTC-Wert mit der Abdeckung über alle Noten, der zeitlichen Streuung und einem Tonhöhenfaktor. Die ersten drei Lieder hatten 22/297, 28/287 und 105/326 starke Anker. Diese geringe Abdeckung drückte den gesamten Score auf 6–28 %, obwohl viele dieser Anker musikalisch plausibel lagen.

Im erweiterten Pilot erreichten 26,6 % von 6.528 ausgerichteten Noten die unveränderte Ankerschwelle 0,48. Bei Noten ab 350 ms waren es 18,1 %, bei kürzeren 27,6 %. Nach einer chartseitigen Pause ab 600 ms waren es 23,7 %, gegenüber 26,7 % bei kürzeren Abständen. Bei mindestens dreimal wiederkehrenden Wortformen erreichte der stärkste Anker des Wortes in 21,9 % der Fälle die Schwelle, gegenüber 44,2 % bei anderen Wortformen. Das sind Beobachtungen im Pilot. Die Kategorien unterscheiden sich auch durch Wortlänge, Stil und Aufnahme.

Die TXT-Wortgrenzen werden aus Leerzeichen vor oder nach Silben und aus Phrasenwechseln gebildet. Bei über mehrere Noten verteilten Wörtern erreichte die stärkste Silbe in 42,4 % der Fälle die Schwelle, gegenüber 25,0 % bei Ein-Noten-Wörtern. Diese Werte spiegeln auch die höhere Zahl möglicher Anker pro Wort. Bei einer leeren oder rein symbolischen Note gibt es kein CTC-Token. In den 15 Charts traf das auf 432 von 6.960 Noten zu. Solche Noten fließen weiter in die akustische Pitch- und Aktivitätsmessung ein.

MMS_FA ist ein mehrsprachiges Sprachmodell. Es erwartet normalisierten Text und liefert Zeichenintervalle. Vokaldehnungen, Tonwechsel innerhalb einer Silbe und lange Instrumentalabschnitte können mit diesem Modell Timinganker verwischen. Ein Zeichenende misst insbesondere nach einer lang gehaltenen Silbe nicht sicher das Notenende. Die Erkennung nutzt für Längen eine separate periodische Pitch- beziehungsweise Stimmgrenze. Nicht lateinische Schriften benötigen zusätzliche Romanisierung. Die Pilotsprachen Englisch, Deutsch, Französisch und Spanisch erlauben keine Aussage über andere Schriftsysteme. [TorchAudio MMS-FA](https://docs.pytorch.org/audio/2.6.0/tutorials/forced_alignment_for_multilingual_data_tutorial.html)

Die vorhandenen Demucs-Zwischenergebnisse liefern F0 und RMS. Pitch und Stimmaktivität bestätigten bei fast allen geprüften Originalen dieselben globalen Zeitpunkte wie die stärkeren Textanker. Eine isolierte Gesangsspur mit bekannter Ground Truth lag nicht vor. Instrumentreste, Backgroundgesang und Überlagerungen bleiben mögliche Ursachen von lokalen Fehlmessungen. Die Diagnose zählt solche Hinweise nicht als nachgewiesene Trennfehler.

## Messung und Bewertung

Die globale Messung korreliert geglättete Stimmaktivität und die oktavunabhängige Tonhöhenfolge mit den TXT-Noten in getrennten 15-Sekunden-Abschnitten. Sie durchsucht ±6 Sekunden je Abschnitt, verwirft schwache und mehrdeutige Maxima und passt GAP und Drift über zusammenhängende Inlier robust an. Starke CTC-Anker dienen als unabhängige Textprüfung. Der CTC-Pfad wird nicht anhand der Chartzeiten vorpositioniert. Bei klar widersprechenden Textankern wird der globale Befund zurückgehalten.

GAP und Drift haben getrennte Streuungsgrenzen und Einstufungen. Die angegebene Unsicherheit ist eine konservative Auflösungsgrenze aus Abschnittsstreuung, Abdeckung und Zeitraster. Sie ist kein kalibriertes statistisches Konfidenzintervall. Ein Fehlerbefund erfordert, dass die Abweichung einschließlich dieser Grenze außerhalb der Toleranz liegt. ±200-ms-Änderungen liegen bei 200 ms Toleranz daher oft im unentscheidbaren Bereich. Lokale Hinweise erfordern starke Textanker, Pitch-Plausibilität und Nachbaranker. Längen benötigen zusätzlich eine beobachtete akustische Endgrenze. Bis zur manuellen Kalibrierung lösen lokale Audiohinweise allein keinen Songstatus „Fehlerhaft“ aus. Die Tonhöhenmessung bleibt bei Mehrstimmigkeit eingeschränkt. 

## Ergebnisse bei 200 ms Toleranz

Der Pilot umfasste 15 Songs. Zwölf waren gegenüber dem ersten Pilot neu. Die Laufzeiten der Songs lagen zwischen 126 und 517 s. Die Auswahl enthält Pop, Rock, Metal, Rap und Tanzmusik sowie Solo- und mehrstimmigen Gesang. Die mittlere Auswertung pro Original mit vorhandenem Audiocache betrug 0,46 s. Die GPU-Audiovorstufe bei den neu verarbeiteten Songs benötigte je nach Aufnahme ungefähr 10–40 s.

| Fehlerart | Algorithmisch gestützt | Unsicher | Kein Befund trotz Änderung | Mittlerer Fehler der Veränderung |
|---|---:|---:|---:|---:|
| GAP ±200, ±500, ±1000 ms | 56/90 | 34/90 | 0/90 | 5,24 ms bei 84 messbaren Fällen |
| Drift, 1 % Zeitdehnung | 12/15 | 3/15 | 0/15 | 26,89 ms bei 13 messbaren Fällen |
| Verschobene Note | 10/15 | 5/15 | 0/15 | 0,73 ms bei 14 messbaren Fällen |
| Verlängerte Note | 7/15 | 6/15 | 2/15 | 0,06 ms bei 11 messbaren Fällen |

Bei ±500 und ±1000 ms wurden 56/60 GAP-Änderungen gestützt. Alle 30 ±200-ms-Fälle blieben unsicher. Bei den zwölf neuen Songs wurden 44/72 GAP-, 10/12 Drift-, 9/12 Positions- und 7/12 Längenänderungen gestützt. Eine Driftkopie erzeugte zusätzlich einen neuen lokalen Hinweis. Die zwölf Kontrollpaarungen mit falschem Audio ähnlicher Dauer ergaben keine gestützten globalen oder lokalen Befunde.

Bei denselben 27 Varianten des ersten Piloten gab es zuvor 21 Kandidaten ohne Freigabe auf Songebene. Jetzt gab es 17 Kandidaten, davon 15 mit ausreichender Evidenz für die jeweilige Fehlerart. Die Kandidatenquote sank. Auf 14 von 15 Originalen konnte das Programm GAP und Drift separat als innerhalb der Toleranz bewerten. Der verbleibende Song hatte keine ausreichend konsistente globale Messung. Die vollständige Synchronität der einzelnen Noten bleibt in allen 15 Originalen unbestätigt.

Die Fehlerwerte in der Tabelle beziehen sich auf die Differenz zwischen Original und manipulierter Kopie, jeweils mit demselben Audio. Sie messen die Reaktion auf die Änderung der TXT-Datei. Sie belegen keine absolute Übereinstimmung mit realen Gesangseinsätzen. Absolute Fehlklassifikationen bei Originalen lassen sich ohne bestätigte Referenzen nicht zählen.

## Manuelle Referenz

Die lokale Hörprüfung enthält zwölf kurze, vorab ausgewählte Ausschnitte aus vier zusätzlichen Pilotaufnahmen. Die vorläufigen Modellzeiten sind auf der Seite ausgeblendet. In der Seite können hörbare Einsätze und eindeutig erkennbare Notenenden in Millisekunden im Clip bestätigt und als CSV gespeichert werden. Leere Felder bleiben offen. Die Auswertung zeigt den Median des zeitlichen Fehlers und den medianen absoluten Fehler für die TXT- und Modellzeiten. Zum Kalibrieren werden erst die bestätigten Werte ausgewertet.

```powershell
.venv\Scripts\python UltraStarTimingInspector\reference_review.py songs UltraStarTimingInspector\reference-review --score bestaetigte-zeiten.csv
```

Rohdaten stehen in `pilot-expanded.json` und `pilot-negative-controls.json`. Der erweiterte Injektionstest ist reproduzierbar.

```powershell
.venv\Scripts\python UltraStarTimingInspector\pilot.py songs UltraStarTimingInspector\pilot-expanded.json --expanded
```
