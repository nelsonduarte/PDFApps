#!/usr/bin/env python3
"""Generate complete listingData CSV for Microsoft Partner Center submission.

Output: ../listingData-9P70QGR8BSMZ-filled.csv (UTF-8 with BOM)
Importable via Partner Center > Listagens na Store > Importar listagens.
"""
import csv
import os

LANGS = ['en-us', 'pt-pt', 'es-es', 'fr-fr', 'de-de', 'zh-cn', 'it-it', 'nl-nl']

# ============================================================
# DESCRIPTIONS
# ============================================================
DESCRIPTION = {}

DESCRIPTION['en-us'] = '''PDFApps is a fast, offline, free PDF editor with everything you need in one app: no subscriptions, no accounts, no cloud uploads.

\U0001F6E0️  15 BUILT-IN TOOLS
• Split, merge, rotate, extract, reorder pages
• Compress, with three levels to choose from
• OCR (needs Tesseract, installed separately)
• Convert to/from DOCX, PPTX, XLSX, HTML, EPUB, TXT, images
• Watermark, page numbers, N-up printing
• Encrypt with AES-256, decrypt
• Visual editor: redact, add text, images, signatures, highlights, notes
• Metadata viewer

\U0001F3AF WORKFLOW
• Continuous-scroll viewer with night mode
• Tabbed viewing — open multiple PDFs at once
• Presentation mode (F5) and fullscreen (F11)
• Drag and drop, multi-select PDF open
• Pipeline mode: chain tools before saving

\U0001F30D LANGUAGES
English, Portuguese, Spanish, French, German, Chinese, Italian, Dutch.

\U0001F512 PRIVACY
100% offline. No subscriptions, no cloud uploads, no telemetry, no account required. Your PDFs never leave your computer.

'''

DESCRIPTION['pt-pt'] = '''PDFApps é um editor de PDF rápido, gratuito e 100% offline para Windows. Reúne 15 ferramentas essenciais numa só aplicação, sem subscrições, sem contas e sem enviar os seus ficheiros para a cloud — tudo é processado localmente no seu computador.

Construído para quem valoriza privacidade, desempenho e simplicidade. Código aberto sob licença MIT.

══ AS 15 FERRAMENTAS ══

• Juntar PDFs: combine vários ficheiros num só, com reordenação por arrastar.
• Dividir PDF: divida um PDF em vários ficheiros, por intervalos de páginas.
• Comprimir PDF: reduza o tamanho dos ficheiros, com três níveis à escolha.
• Converter: PDF para Word, Excel, PowerPoint, HTML, TXT, JPG, PNG, e vice-versa.
• OCR (reconhecimento de texto): torne PDFs digitalizados pesquisáveis, nos idiomas que tiver instalados no Tesseract (instala-se à parte).
• Reordenar páginas: arraste as páginas para mudar a ordem, ou elimine-as.
• Rodar páginas: corrija a orientação de páginas individuais ou de todo o documento.
• Marca de água: aplique um PDF (marca de água ou carimbo) às páginas, por baixo ou por cima do conteúdo.
• Numeração de páginas: insira números com formato e posição personalizáveis.
• N-up (várias páginas por folha): coloque 2, 4, 6 ou mais páginas numa só folha A4.
• Encriptar e desencriptar: proteja PDFs com palavra-passe (AES-256) ou remova a proteção.
• Extrair páginas: copie páginas específicas para um PDF novo.
• Editor visual: censure conteúdo, adicione texto, imagens, assinaturas, realces, desenhos e notas, e preencha formulários.
• Informações: veja os metadados, o número de páginas e o tamanho do ficheiro.
• Importar: converta JPG, PNG, DOCX, XLSX, PPTX, TXT, HTML e EPUB para PDF.

══ PORQUE ESCOLHER PDFAPPS ══

✓ 100% Offline — os seus ficheiros nunca saem do computador.
✓ Sem subscrição — gratuito hoje, gratuito amanhã, sem upsells.
✓ Sem conta — não precisa de email, palavra-passe ou cartão de crédito.
✓ Sem publicidade — interface limpa, sem distrações.
✓ Código aberto — auditável no GitHub sob licença MIT.
✓ Rápido — arranca em segundos e processa PDFs grandes sem travar.
✓ 8 idiomas — Português, Inglês, Espanhol, Francês, Alemão, Italiano, Holandês e Chinês.
✓ Modo claro e escuro, com um clique.

══ PRIVACIDADE ══

O PDFApps é o oposto das ferramentas online de PDF: nada do que abre é carregado para servidores nem partilhado. A versão da Microsoft Store não faz ligações à Internet: as atualizações chegam pela própria Store.

══ IDEAL PARA ══

• Profissionais que lidam com documentos confidenciais (advogados, médicos, contabilistas).
• Estudantes que precisam de juntar, dividir ou anotar materiais de estudo.
• Empresas que querem evitar serviços cloud que não cumprem o RGPD.
• Qualquer pessoa cansada de subscrições caras para tarefas simples.

Descarregue, instale e comece a editar PDFs em menos de um minuto. Sem registo, sem truques, sem limites.
'''

DESCRIPTION['es-es'] = '''PDFApps es un editor de PDF rápido, offline y gratuito con todo lo que necesita en una sola aplicación, sin suscripciones, sin cuentas y sin subidas a la nube.

\U0001F6E0️  15 HERRAMIENTAS INTEGRADAS
• Dividir, unir, rotar, extraer, reordenar páginas
• Comprimir, con tres niveles a elegir
• OCR (necesita Tesseract, que se instala aparte)
• Convertir desde/hacia DOCX, PPTX, XLSX, HTML, EPUB, TXT, imágenes
• Marca de agua, números de página, impresión N-up
• Cifrar con AES-256, descifrar
• Editor visual: censurar, añadir texto, imágenes, firmas, resaltados, notas
• Visor de metadatos

\U0001F3AF FLUJO DE TRABAJO
• Visor de desplazamiento continuo con modo nocturno
• Vista por pestañas — abra varios PDF a la vez
• Modo presentación (F5) y pantalla completa (F11)
• Arrastrar y soltar, selección múltiple al abrir
• Modo pipeline: encadene herramientas antes de guardar

\U0001F30D IDIOMAS
Inglés, Portugués, Español, Francés, Alemán, Chino, Italiano, Holandés.

\U0001F512 PRIVACIDAD
100% sin conexión. Sin suscripciones, sin nube, sin telemetría, sin cuenta. Sus PDF nunca salen de su ordenador.

'''

DESCRIPTION['fr-fr'] = '''PDFApps est un éditeur PDF rapide, hors ligne et gratuit qui contient tout ce dont vous avez besoin dans une seule application — pas d\'abonnements, pas de comptes, pas d\'envois vers le cloud.

\U0001F6E0️  15 OUTILS INTÉGRÉS
• Diviser, fusionner, faire pivoter, extraire, réorganiser les pages
• Compresser, avec trois niveaux au choix
• OCR (nécessite Tesseract, à installer séparément)
• Convertir depuis/vers DOCX, PPTX, XLSX, HTML, EPUB, TXT, images
• Filigrane, numérotation des pages, impression N-up
• Chiffrer avec AES-256, déchiffrer
• Éditeur visuel : caviarder, ajouter du texte, images, signatures, surlignages, notes
• Visualiseur de métadonnées

\U0001F3AF FLUX DE TRAVAIL
• Visualiseur à défilement continu avec mode nuit
• Vue par onglets — ouvrez plusieurs PDF à la fois
• Mode présentation (F5) et plein écran (F11)
• Glisser-déposer, ouverture multi-sélection
• Mode pipeline : enchaînez les outils avant d\'enregistrer

\U0001F30D LANGUES
Anglais, Portugais, Espagnol, Français, Allemand, Chinois, Italien, Néerlandais.

\U0001F512 CONFIDENTIALITÉ
100% hors ligne. Pas d\'abonnement, pas de cloud, pas de télémétrie, pas de compte requis. Vos PDF ne quittent jamais votre ordinateur.

'''

DESCRIPTION['de-de'] = '''PDFApps ist ein schneller, kostenloser Offline-PDF-Editor mit allem, was Sie brauchen, in einer App — keine Abonnements, keine Konten, keine Cloud-Uploads.

\U0001F6E0️  15 INTEGRIERTE WERKZEUGE
• Seiten teilen, zusammenführen, drehen, extrahieren, neu anordnen
• Komprimieren mit drei Stufen zur Auswahl
• OCR (benötigt Tesseract, separat zu installieren)
• Konvertieren von/zu DOCX, PPTX, XLSX, HTML, EPUB, TXT, Bildern
• Wasserzeichen, Seitenzahlen, N-up-Druck
• Mit AES-256 verschlüsseln, entschlüsseln
• Visueller Editor: schwärzen, Text, Bilder, Signaturen, Hervorhebungen, Notizen hinzufügen
• Metadaten-Anzeige

\U0001F3AF WORKFLOW
• Endlos-Scroll-Viewer mit Nachtmodus
• Tab-Ansicht — mehrere PDFs gleichzeitig öffnen
• Präsentationsmodus (F5) und Vollbild (F11)
• Drag-and-Drop, Mehrfachauswahl beim Öffnen
• Pipeline-Modus: Werkzeuge vor dem Speichern verketten

\U0001F30D SPRACHEN
Englisch, Portugiesisch, Spanisch, Französisch, Deutsch, Chinesisch, Italienisch, Niederländisch.

\U0001F512 DATENSCHUTZ
100% offline. Keine Abonnements, keine Cloud-Uploads, keine Telemetrie, kein Konto erforderlich. Ihre PDFs verlassen niemals Ihren Computer.

'''

DESCRIPTION['zh-cn'] = '''PDFApps 是一款快速、离线、免费的 PDF 编辑器，一个应用包含您需要的一切——无需订阅、无需账号、无需上传到云端。

\U0001F6E0️  15 种内置工具
• 拆分、合并、旋转、提取、重排页面
• 压缩（三个级别可选）
• OCR（需要另行安装 Tesseract）
• 与 DOCX、PPTX、XLSX、HTML、EPUB、TXT、图像互转
• 水印、页码、多页合一打印
• AES-256 加密、解密
• 可视化编辑器：涂黑、添加文本、图像、签名、高亮、注释
• 元数据查看器

\U0001F3AF 工作流
• 连续滚动查看器，支持夜间模式
• 多标签查看——同时打开多个 PDF
• 演示模式 (F5) 和全屏 (F11)
• 拖放、多选打开
• 管道模式：保存前串联多个工具

\U0001F30D 语言
英语、葡萄牙语、西班牙语、法语、德语、中文、意大利语、荷兰语。

\U0001F512 隐私
100% 离线。无订阅，无云上传，无遥测，无需账号。您的 PDF 永远不离开您的电脑。

'''

DESCRIPTION['it-it'] = '''PDFApps è un editor PDF veloce, offline e gratuito con tutto ciò che ti serve in un\'unica app — niente abbonamenti, niente account, niente upload sul cloud.

\U0001F6E0️  15 STRUMENTI INTEGRATI
• Dividi, unisci, ruota, estrai, riordina pagine
• Comprimi, con tre livelli a scelta
• OCR (richiede Tesseract, da installare a parte)
• Conversione da/verso DOCX, PPTX, XLSX, HTML, EPUB, TXT, immagini
• Filigrana, numerazione pagine, stampa N-up
• Cifra con AES-256, decifra
• Editor visivo: oscura, aggiungi testo, immagini, firme, evidenziazioni, note
• Visualizzatore metadati

\U0001F3AF WORKFLOW
• Visualizzatore a scorrimento continuo con modalità notte
• Vista a schede — apri più PDF contemporaneamente
• Modalità presentazione (F5) e schermo intero (F11)
• Trascina e rilascia, apertura multi-selezione
• Modalità pipeline: concatena strumenti prima di salvare

\U0001F30D LINGUE
Inglese, Portoghese, Spagnolo, Francese, Tedesco, Cinese, Italiano, Olandese.

\U0001F512 PRIVACY
100% offline. Niente abbonamenti, niente cloud, niente telemetria, nessun account richiesto. I tuoi PDF non lasciano mai il computer.

'''

DESCRIPTION['nl-nl'] = '''PDFApps is een snelle, offline en gratis PDF-editor met alles wat u nodig heeft in één app — geen abonnementen, geen accounts, geen cloud-uploads.

\U0001F6E0️  15 INGEBOUWDE TOOLS
• Splitsen, samenvoegen, roteren, extraheren, pagina\'s herordenen
• Comprimeren, met drie niveaus
• OCR (vereist Tesseract, apart te installeren)
• Conversie van/naar DOCX, PPTX, XLSX, HTML, EPUB, TXT, afbeeldingen
• Watermerk, paginanummers, N-up afdrukken
• Versleutelen met AES-256, ontsleutelen
• Visuele editor: censureren, tekst, afbeeldingen, handtekeningen, markeringen, notities toevoegen
• Metadata-viewer

\U0001F3AF WORKFLOW
• Doorlopende-scroll viewer met nachtmodus
• Tab-weergave — meerdere PDF\'s tegelijk openen
• Presentatiemodus (F5) en volledig scherm (F11)
• Slepen en neerzetten, multi-selectie bij openen
• Pipeline-modus: tools aaneenrijgen vóór opslaan

\U0001F30D TALEN
Engels, Portugees, Spaans, Frans, Duits, Chinees, Italiaans, Nederlands.

\U0001F512 PRIVACY
100% offline. Geen abonnementen, geen cloud-uploads, geen telemetrie, geen account nodig. Uw PDF\'s verlaten nooit uw computer.

'''

# ============================================================
# RELEASE NOTES
# ============================================================
RELEASE_NOTES = {}
RELEASE_NOTES['en-us'] = '''Version 1.15.3: Redaction fix and security updates

• Important: if you used Redact / Censor or Edit existing text, or replaced existing numbers in Page numbers, in version 1.15.2 or earlier, the text you removed may still be in those files. Redo the redaction from the original document with this version before sharing it again. After the update, PDFApps shows this warning when it starts, until you close it.
• Redaction now removes the text on pages turned by 90, 180 or 270 degrees. Before, the words under the black box could stay in the file.
• Every redaction is checked before saving. If PDFApps cannot confirm it, nothing is saved and a message tells you which page.
• Redaction works around a defect in the PDF library that could move the redacted text instead of removing it.
• Redaction does not remove text from bookmarks, attachments, document properties, the accessibility structure, JavaScript or page labels.
• Compression no longer closes the app on rare PDFs.
• Helper programs are never started from the current folder.
• Saving a result no longer damages the chosen file when the save fails, and saving or discarding one tab no longer deletes the unsaved results of other tabs.
'''
RELEASE_NOTES['pt-pt'] = '''Versão 1.15.3: Correção da redação e atualizações de segurança

• Importante: se usou Redigir / Censurar ou Editar texto existente, ou substituiu números existentes em Numeração de páginas, na versão 1.15.2 ou anterior, o texto que removeu pode continuar nesses ficheiros. Refaça a redação a partir do documento original com esta versão antes de o voltar a partilhar. Depois da atualização, o PDFApps mostra este aviso ao arrancar, até o fechar.
• A redação passa a remover o texto em páginas rodadas a 90, 180 ou 270 graus. Antes, as palavras sob a caixa preta podiam continuar no ficheiro.
• Cada redação é verificada antes de gravar. Se o PDFApps não a conseguir confirmar, não grava nada e uma mensagem indica a página.
• A redação contorna um defeito da biblioteca de PDF que podia mover o texto redigido em vez de o remover.
• A redação não remove texto dos marcadores, anexos, propriedades do documento, estrutura de acessibilidade, JavaScript nem etiquetas de página.
• A compressão deixa de fechar a aplicação em PDFs raros.
• Os programas auxiliares nunca são iniciados a partir da pasta atual.
• Gravar um resultado deixa de danificar o ficheiro escolhido quando a gravação falha, e gravar ou descartar um separador deixa de apagar os resultados por gravar dos outros separadores.
'''
RELEASE_NOTES['es-es'] = '''Versión 1.15.3: Corrección de la censura y actualizaciones de seguridad

• Importante: si usó Redactar / Censurar o Editar texto existente, o sustituyó números existentes en Numeración de páginas, en la versión 1.15.2 o anterior, el texto que eliminó puede seguir en esos archivos. Vuelva a censurar el documento original con esta versión antes de compartirlo de nuevo. Tras la actualización, PDFApps muestra este aviso al iniciarse, hasta que lo cierre.
• La censura ahora elimina el texto en páginas giradas 90, 180 o 270 grados. Antes, las palabras bajo el recuadro negro podían seguir en el archivo.
• Cada censura se comprueba antes de guardar. Si PDFApps no puede confirmarla, no guarda nada y un mensaje indica la página.
• La censura sortea un defecto de la biblioteca PDF que podía mover el texto censurado en lugar de eliminarlo.
• La censura no elimina texto de los marcadores, los adjuntos, las propiedades del documento, la estructura de accesibilidad, el JavaScript ni las etiquetas de página.
• La compresión ya no cierra la aplicación en algunos PDF poco habituales.
• Los programas auxiliares nunca se inician desde la carpeta actual.
• Guardar un resultado ya no daña el archivo elegido cuando falla el guardado, y guardar o descartar una pestaña ya no borra los resultados sin guardar de las demás.
'''
RELEASE_NOTES['fr-fr'] = '''Version 1.15.3 : Correction du caviardage et mises à jour de sécurité

• Important : si, dans la version 1.15.2 ou antérieure, vous avez utilisé Caviarder / Censurer ou Modifier le texte existant, ou remplacé des numéros existants avec Numérotation des pages, le texte supprimé peut encore se trouver dans ces fichiers. Caviardez de nouveau le document d\'origine avec cette version avant de le partager. Après la mise à jour, PDFApps affiche cet avertissement au démarrage, jusqu\'à ce que vous le fermiez.
• Le caviardage supprime désormais le texte sur les pages tournées de 90, 180 ou 270 degrés. Auparavant, les mots sous le rectangle noir pouvaient rester dans le fichier.
• Chaque caviardage est vérifié avant l\'enregistrement. Si PDFApps ne peut pas le confirmer, rien n\'est enregistré et un message indique la page.
• Le caviardage contourne un défaut de la bibliothèque PDF qui pouvait déplacer le texte caviardé au lieu de le supprimer.
• Le caviardage ne supprime pas le texte des signets, des pièces jointes, des propriétés du document, de la structure d\'accessibilité, du JavaScript ni des étiquettes de page.
• La compression ne ferme plus l\'application sur de rares PDF.
• Les programmes auxiliaires ne sont jamais lancés depuis le dossier courant.
• L\'enregistrement d\'un résultat n\'abîme plus le fichier choisi en cas d\'échec, et enregistrer ou abandonner un onglet ne supprime plus les résultats non enregistrés des autres onglets.
'''
RELEASE_NOTES['de-de'] = '''Version 1.15.3: Korrektur der Schwärzung und Sicherheitsupdates

• Wichtig: Wenn Sie in Version 1.15.2 oder früher Schwärzen / Zensieren oder Vorhandenen Text bearbeiten verwendet oder vorhandene Nummern in Seitenzahlen ersetzt haben, kann der entfernte Text noch in diesen Dateien stehen. Schwärzen Sie das Originaldokument mit dieser Version erneut, bevor Sie es wieder weitergeben. Nach dem Update zeigt PDFApps diesen Hinweis beim Start an, bis Sie ihn schließen.
• Die Schwärzung entfernt den Text jetzt auch auf Seiten, die um 90, 180 oder 270 Grad gedreht sind. Bisher konnten die Wörter unter dem schwarzen Kasten in der Datei bleiben.
• Jede Schwärzung wird vor dem Speichern geprüft. Kann PDFApps sie nicht bestätigen, wird nichts gespeichert und eine Meldung nennt die Seite.
• Die Schwärzung umgeht einen Fehler der PDF-Bibliothek, der geschwärzten Text verschieben statt entfernen konnte.
• Die Schwärzung entfernt keinen Text aus Lesezeichen, Anhängen, Dokumenteigenschaften, der Barrierefreiheitsstruktur, JavaScript oder Seitenbeschriftungen.
• Die Komprimierung schließt die App bei seltenen PDFs nicht mehr.
• Hilfsprogramme werden nie aus dem aktuellen Ordner gestartet.
• Das Speichern eines Ergebnisses beschädigt die gewählte Datei nicht mehr, wenn es fehlschlägt, und Speichern oder Verwerfen in einem Tab löscht nicht mehr die ungespeicherten Ergebnisse der anderen Tabs.
'''
RELEASE_NOTES['zh-cn'] = '''版本 1.15.3：涂黑修复及安全更新

• 重要：如果您在 1.15.2 或更早版本中使用过“涂黑/遮盖”或“编辑现有文字”，或在“页码”中替换过现有页码，已删除的文字可能仍留在这些文件中。请在再次分享之前，用此版本从原始文档重新涂黑。更新后，PDFApps 会在启动时显示此提醒，直到您将其关闭。
• 涂黑现在也会删除旋转了 90、180 或 270 度的页面上的文字。以前，黑框下的文字可能仍留在文件中。
• 每次涂黑在保存前都会经过检查。如果 PDFApps 无法确认，则不会保存任何内容，并提示所在页码。
• 涂黑会绕过 PDF 库的一个缺陷，该缺陷可能会移动被涂黑的文字，而不是将其删除。
• 涂黑不会删除书签、附件、文档属性、无障碍结构、JavaScript 或页面标签中的文字。
• 在少数 PDF 上，压缩不再导致应用关闭。
• 辅助程序不再从当前文件夹启动。
• 保存失败时不再损坏所选文件；在一个标签页中保存或放弃结果，不再删除其他标签页中未保存的结果。
'''
RELEASE_NOTES['it-it'] = '''Versione 1.15.3: Correzione dell\'oscuramento e aggiornamenti di sicurezza

• Importante: se nella versione 1.15.2 o precedente hai usato Oscura / Censura o Modifica testo esistente, o hai sostituito numeri esistenti in Numerazione pagine, il testo rimosso potrebbe essere ancora presente in quei file. Oscura di nuovo il documento originale con questa versione prima di condividerlo. Dopo l\'aggiornamento, PDFApps mostra questo avviso all\'avvio, finché non lo chiudi.
• L\'oscuramento ora rimuove il testo anche nelle pagine ruotate di 90, 180 o 270 gradi. Prima le parole sotto il riquadro nero potevano restare nel file.
• Ogni oscuramento viene verificato prima del salvataggio. Se PDFApps non può confermarlo, non salva nulla e un messaggio indica la pagina.
• L\'oscuramento aggira un difetto della libreria PDF che poteva spostare il testo oscurato invece di rimuoverlo.
• L\'oscuramento non rimuove il testo da segnalibri, allegati, proprietà del documento, struttura di accessibilità, JavaScript o etichette di pagina.
• La compressione non chiude più l\'app su rari PDF.
• I programmi ausiliari non vengono mai avviati dalla cartella corrente.
• Il salvataggio di un risultato non danneggia più il file scelto quando non riesce, e salvare o scartare una scheda non elimina più i risultati non salvati delle altre schede.
'''
RELEASE_NOTES['nl-nl'] = '''Versie 1.15.3: Oplossing voor redigeren en beveiligingsupdates

• Belangrijk: als u in versie 1.15.2 of eerder Redigeren / Censureren of Bestaande tekst bewerken hebt gebruikt, of bestaande nummers in Paginanummers hebt vervangen, kan de verwijderde tekst nog in die bestanden staan. Redigeer het originele document opnieuw met deze versie voordat u het weer deelt. Na de update toont PDFApps deze waarschuwing bij het starten, totdat u die sluit.
• Redigeren verwijdert nu ook de tekst op pagina\'s die 90, 180 of 270 graden zijn gedraaid. Eerder konden de woorden onder het zwarte vlak in het bestand blijven staan.
• Elke redactie wordt vóór het opslaan gecontroleerd. Als PDFApps die niet kan bevestigen, wordt niets opgeslagen en noemt een melding de pagina.
• Redigeren omzeilt een fout in de PDF-bibliotheek die geredigeerde tekst kon verplaatsen in plaats van verwijderen.
• Redigeren verwijdert geen tekst uit bladwijzers, bijlagen, documenteigenschappen, de toegankelijkheidsstructuur, JavaScript of paginalabels.
• Comprimeren sluit de app niet meer af bij zeldzame PDF\'s.
• Hulpprogramma\'s worden nooit vanuit de huidige map gestart.
• Het opslaan van een resultaat beschadigt het gekozen bestand niet meer als het mislukt, en opslaan of verwerpen in één tabblad verwijdert niet langer de niet-opgeslagen resultaten van andere tabbladen.
'''

# ============================================================
# TITLE
# ============================================================
TITLE = {
    'en-us': 'pdfapps',  # User chose lowercase
    'pt-pt': 'pdfapps',
    'es-es': 'PDFApps',
    'fr-fr': 'PDFApps',
    'de-de': 'PDFApps',
    'zh-cn': 'PDFApps',
    'it-it': 'PDFApps',
    'nl-nl': 'PDFApps',
}

# ============================================================
# FEATURE 1 (single tagline, max 200 chars)
# ============================================================
FEATURE1 = {
    'en-us': 'All-in-one PDF editor with 15 tools — split, merge, OCR, compress, watermark, edit, sign, and more. 100% offline, no subscription, no account, no cloud uploads.',
    'pt-pt': 'Editor de PDF tudo-em-um com 15 ferramentas — dividir, juntar, OCR, comprimir, marca de água, editar, assinar e mais. 100% offline, sem subscrição, sem conta, sem cloud.',
    'es-es': 'Editor de PDF todo en uno con 15 herramientas — dividir, unir, OCR, comprimir, marca de agua, editar, firmar y más. 100% offline, sin suscripción, sin cuenta, sin nube.',
    'fr-fr': 'Éditeur PDF tout-en-un avec 15 outils — diviser, fusionner, OCR, compresser, filigraner, éditer, signer et plus. 100% hors ligne, sans abonnement, sans compte, sans cloud.',
    'de-de': 'All-in-One-PDF-Editor mit 15 Werkzeugen — teilen, zusammenführen, OCR, komprimieren, Wasserzeichen, bearbeiten, signieren und mehr. 100% offline, ohne Abo, ohne Konto, ohne Cloud.',
    'zh-cn': '集 15 种工具于一身的 PDF 编辑器——拆分、合并、OCR、压缩、加水印、编辑、签名等。100% 离线，无订阅、无账号、无云端。',
    'it-it': 'Editor PDF tutto-in-uno con 15 strumenti — dividi, unisci, OCR, comprimi, filigrana, modifica, firma e altro. 100% offline, senza abbonamento, senza account, senza cloud.',
    'nl-nl': 'All-in-one PDF-editor met 15 tools — splitsen, samenvoegen, OCR, comprimeren, watermerk, bewerken, ondertekenen en meer. 100% offline, geen abonnement, geen account, geen cloud.',
}

# ============================================================
# SEARCH TERMS (1-6, max 30 chars each)
# ============================================================
SEARCH_TERMS = {
    'en-us': ['PDF editor offline', 'Offline PDF tools', 'Compress PDF offline', 'OCR PDF multi-language', 'PDF watermark tool', 'Free pdf apps'],
    'pt-pt': ['PDF editor offline', 'offline PDF tools', 'PDF splitter software', 'paginate PDF documents', '', ''],
    'es-es': ['editor de pdf offline', 'herramientas pdf offline', 'unir pdf', 'comprimir pdf', 'ocr pdf', 'pdf gratis'],
    'fr-fr': ['editeur pdf hors ligne', 'outils pdf hors ligne', 'fusionner pdf', 'compresser pdf', 'ocr pdf', 'pdf gratuit'],
    'de-de': ['pdf editor offline', 'pdf werkzeuge offline', 'pdf zusammenfuegen', 'pdf komprimieren', 'pdf ocr', 'pdf kostenlos'],
    'zh-cn': ['pdf编辑器离线', 'pdf离线工具', '合并pdf', '压缩pdf', 'pdf ocr', '免费pdf'],
    'it-it': ['editor pdf offline', 'strumenti pdf offline', 'unire pdf', 'comprimere pdf', 'ocr pdf', 'pdf gratis'],
    'nl-nl': ['pdf editor offline', 'pdf tools offline', 'pdf samenvoegen', 'pdf comprimeren', 'pdf ocr', 'gratis pdf'],
}

# ============================================================
# SCREENSHOT URLS (only en-us and pt-pt; others empty)
# ============================================================
SCREENSHOT_URLS = {
    'en-us': [
        'https://developer.microsoft.com/en-us/dashboard/apps/9P70QGR8BSMZ/submissions/1152921505700992693/listings/1152922700025040175/listingassets/3063727465079013565',
        'https://developer.microsoft.com/en-us/dashboard/apps/9P70QGR8BSMZ/submissions/1152921505700992693/listings/1152922700025040175/listingassets/3042372921360863076',
        'https://developer.microsoft.com/en-us/dashboard/apps/9P70QGR8BSMZ/submissions/1152921505700992693/listings/1152922700025040175/listingassets/3024021726938796876',
        'https://developer.microsoft.com/en-us/dashboard/apps/9P70QGR8BSMZ/submissions/1152921505700992693/listings/1152922700025040175/listingassets/3036182175373402679',
    ],
    'pt-pt': [
        'https://developer.microsoft.com/en-us/dashboard/apps/9P70QGR8BSMZ/submissions/1152921505700992693/listings/1152922700025040177/listingassets/3018033713296881548',
    ],
}

# ============================================================
# SCREENSHOT CAPTIONS
# ============================================================
SCREENSHOT_CAPTIONS = {
    'en-us': ['pdfapps viewer', 'Compress pdf with different levels of compression', 'Convert pdfs in different formats', 'Edit mode'],
    'pt-pt': ['Visualizador de pdfs com várias ferramentas'],
}

# ============================================================
# BUILD ROWS
# ============================================================
def lang_values(d, default=''):
    return [d.get(lang, default) for lang in LANGS]

URL_TYPE = 'Caminho relativo (ou URL do ficheiro no Centro de Parceiros)'
TXT = 'Texto'

rows = []

# Header
rows.append(['Field', 'ID', 'Type (Tipo)', 'default'] + LANGS)

# Core text fields
rows.append(['Description', '2', TXT, ''] + lang_values(DESCRIPTION))
rows.append(['ReleaseNotes', '3', TXT, ''] + lang_values(RELEASE_NOTES))
rows.append(['Title', '4', TXT, ''] + lang_values(TITLE))
rows.append(['ShortTitle', '5', TXT, ''] + [''] * 8)
rows.append(['SortTitle', '6', TXT, ''] + [''] * 8)
rows.append(['VoiceTitle', '7', TXT, ''] + [''] * 8)
rows.append(['ShortDescription', '8', TXT, ''] + [''] * 8)
rows.append(['DevStudio', '9', TXT, ''] + ['Nelson Duarte'] * 8)
rows.append(['CopyrightTrademarkInformation', '12', TXT, ''] + ['MIT licence'] * 8)
rows.append(['AdditionalLicenseTerms', '13', TXT, ''] + [''] * 8)

# Desktop screenshots 1-30
for i in range(1, 31):
    row_id = 99 + i  # 1->100
    values = [''] * 8
    if i <= len(SCREENSHOT_URLS['en-us']):
        values[0] = SCREENSHOT_URLS['en-us'][i-1]
    if i <= len(SCREENSHOT_URLS['pt-pt']):
        values[1] = SCREENSHOT_URLS['pt-pt'][i-1]
    rows.append([f'DesktopScreenshot{i}', str(row_id), URL_TYPE, ''] + values)

# Desktop screenshot captions 1-30
for i in range(1, 31):
    row_id = 149 + i
    values = [''] * 8
    if i <= len(SCREENSHOT_CAPTIONS['en-us']):
        values[0] = SCREENSHOT_CAPTIONS['en-us'][i-1]
    if i <= len(SCREENSHOT_CAPTIONS['pt-pt']):
        values[1] = SCREENSHOT_CAPTIONS['pt-pt'][i-1]
    rows.append([f'DesktopScreenshotCaption{i}', str(row_id), TXT, ''] + values)

# Mobile screenshots/captions, Xbox, Holographic - all empty
for prefix, base_id, count in [
    ('MobileScreenshot', 200, 30),
    ('MobileScreenshotCaption', 250, 30),
    ('XboxScreenshot', 300, 30),
    ('XboxScreenshotCaption', 350, 30),
    ('HolographicScreenshot', 400, 30),
    ('HolographicScreenshotCaption', 450, 30),
]:
    type_str = URL_TYPE if 'Caption' not in prefix else TXT
    for i in range(1, count + 1):
        rows.append([f'{prefix}{i}', str(base_id + i - 1), type_str, ''] + [''] * 8)

# SurfaceHub screenshots/captions - start at index 11 per original
for i in range(11, 31):
    rows.append([f'SurfaceHubScreenshot{i}', str(500 + i - 1), URL_TYPE, ''] + [''] * 8)
for i in range(11, 31):
    rows.append([f'SurfaceHubScreenshotCaption{i}', str(550 + i - 1), TXT, ''] + [''] * 8)

# Logos and promo images
rows.append(['StoreLogo720x1080', '600', URL_TYPE, ''] + [''] * 8)
rows.append(['StoreLogo1080x1080', '601', URL_TYPE, ''] + [''] * 8)
rows.append(['StoreLogo300x300', '602', URL_TYPE, ''] + [''] * 8)
rows.append(['OverrideLogosForWin10', '603', 'True/False', ''] + ['False'] * 8)
rows.append(['StoreLogoOverride150x150', '604', URL_TYPE, ''] + [''] * 8)
rows.append(['StoreLogoOverride71x71', '605', URL_TYPE, ''] + [''] * 8)
rows.append(['PromoImage1920x1080', '606', URL_TYPE, ''] + [''] * 8)
rows.append(['PromoImage2400x1200', '607', URL_TYPE, ''] + [''] * 8)
rows.append(['XboxBrandedKeyArt584x800', '608', URL_TYPE, ''] + [''] * 8)
rows.append(['XboxTitledHero1920x1080', '609', URL_TYPE, ''] + [''] * 8)
rows.append(['XboxFeaturedPromo1080x1080', '610', URL_TYPE, ''] + [''] * 8)
rows.append(['OptionalPromo358x358', '611', URL_TYPE, ''] + [''] * 8)
rows.append(['OptionalPromo1000x800', '612', URL_TYPE, ''] + [''] * 8)
rows.append(['OptionalPromo414x180', '613', URL_TYPE, ''] + [''] * 8)

# Features 1-20
for i in range(1, 21):
    row_id = 699 + i
    values = [''] * 8
    if i == 1:
        values = lang_values(FEATURE1)
    rows.append([f'Feature{i}', str(row_id), TXT, ''] + values)

# Hardware reqs
for i in range(1, 12):
    rows.append([f'MinimumHardwareReq{i}', str(799 + i), TXT, ''] + [''] * 8)
for i in range(1, 12):
    rows.append([f'RecommendedHardwareReq{i}', str(849 + i), TXT, ''] + [''] * 8)

# Search terms 1-7
for i in range(1, 8):
    row_id = 899 + i
    values = []
    for lang in LANGS:
        terms = SEARCH_TERMS.get(lang, [])
        values.append(terms[i-1] if i-1 < len(terms) else '')
    rows.append([f'SearchTerm{i}', str(row_id), TXT, ''] + values)

# Trailers
rows.append(['TrailerToPlayAtTopOfListing', '999', URL_TYPE, ''] + [''] * 8)
for i in range(1, 16):
    rows.append([f'Trailer{i}', str(999 + i), URL_TYPE, ''] + [''] * 8)
for i in range(1, 16):
    rows.append([f'TrailerTitle{i}', str(1019 + i), TXT, ''] + [''] * 8)
for i in range(1, 16):
    rows.append([f'TrailerThumbnail{i}', str(1039 + i), URL_TYPE, ''] + [''] * 8)
for i in range(1, 16):
    rows.append([f'TrailerClosedCaption{i}', str(1054 + i), URL_TYPE, ''] + [''] * 8)
for i in range(1, 16):
    rows.append([f'TrailerAudioDescription{i}', str(1069 + i), URL_TYPE, ''] + [''] * 8)

# Trailing empty rows (match original)
for _ in range(24):
    rows.append([''] * 12)

# ============================================================
# WRITE FILE
# ============================================================
script_dir = os.path.dirname(os.path.abspath(__file__))
output_path = os.path.join(script_dir, '..', 'listingData-9P70QGR8BSMZ-filled.csv')
output_path = os.path.normpath(output_path)

with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
    writer = csv.writer(f, quoting=csv.QUOTE_MINIMAL)
    writer.writerows(rows)

print(f'Wrote {len(rows)} rows to {output_path}')
