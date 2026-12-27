"""
CORE_AUTO - Fase 205: CONTATTI E SEGNALAZIONI DI CONTENUTI ILLEGALI.

Perche': il Reg. UE 2022/2065 (DSA) chiede a chi ospita annunci, piccole imprese comprese (l'art. 19
esclude solo la SUA sezione), un punto di contatto unico (artt. 11 e 12), un modulo con cui chiunque
segnala un contenuto illegale (art. 16), la conferma di ricevimento e la decisione a chi segnala
(art. 16 par. 4 e 5), e la motivazione all'host a cui si spegne l'annuncio (art. 17). Il D.Lgs. 70/2003
art. 7 vuole i dati del gestore facili da trovare. Testi letti alla fonte il 27/12/2026.

Qui: l'archivio durevole delle segnalazioni, la pagina `/contatti` e i testi delle email, in 8 lingue.
NESSUN automatismo spegne un annuncio: decide una persona, se no un concorrente spegnerebbe chi vuole.
Un archivio che non si legge o non si scrive SOLLEVA: chi chiama risponde «riprova», mai «ricevuta».
"""
from __future__ import annotations

import html as _html
import json
import secrets
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

from fase201_partner import _ConnCondivisa, _email_norm, _testo

# «minori»: per i reati della direttiva 2011/93/UE nome ed email NON si chiedono (art. 16.2.c).
TIPI = ("truffa", "annuncio_falso", "codice_mancante", "discriminazione", "minori", "altro")
ESITI = ("accolta", "respinta")
MAX_GIORNO = 300                 # tetto GLOBALE: un archivio pubblico non si riempie all'infinito
GIORNI_CONSERVAZIONE = 365       # dopo la decisione; la pagina lo dichiara e il giro orario cancella
LINGUE = ("it", "en", "es", "fr", "de", "pt", "ja", "zh")


class Segnalazioni:
    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], *,
                 orologio: Optional[Callable[[], int]] = None) -> None:
        self._cf = conn_factory
        self._now = orologio or (lambda: int(time.time()))

    def _apri(self) -> sqlite3.Connection:
        return self._cf()

    def inizializza_schema(self) -> None:
        con = self._apri()
        try:
            con.execute("PRAGMA journal_mode=WAL")      # l'elenco dell'admin non ferma chi segnala
            with con:
                con.execute("""CREATE TABLE IF NOT EXISTS segnalazioni (
                    id TEXT PRIMARY KEY, tipo TEXT NOT NULL, dove TEXT NOT NULL,
                    motivo TEXT NOT NULL, nome TEXT NOT NULL, email TEXT NOT NULL,
                    lingua TEXT NOT NULL, ts INTEGER NOT NULL,
                    stato TEXT NOT NULL DEFAULT 'aperta',
                    motivazione TEXT NOT NULL DEFAULT '', decisa_ts INTEGER NOT NULL DEFAULT 0)""")
                # senza dati di chi segnala: il fermo dura anche dopo che la segnalazione e' cancellata
                con.execute("""CREATE TABLE IF NOT EXISTS annunci_fermi (
                    slug TEXT PRIMARY KEY, segnalazione TEXT NOT NULL, ts INTEGER NOT NULL)""")
        finally:
            con.close()

    @staticmethod
    def leggi(dati: Dict[str, Any]) -> Dict[str, Any]:
        """Gli elementi a)-d) dell'art. 16 par. 2, puliti, o {'errore'}. Non scrive niente."""
        tipo = dati.get("tipo")
        if tipo not in TIPI:
            return {"errore": "tipo_non_valido"}
        dove, motivo = _testo(dati.get("dove"), 500), _testo(dati.get("motivo"), 4000)
        if len(dove) < 5:
            return {"errore": "indirizzo_mancante"}
        if len(motivo) < 20:
            return {"errore": "motivo_troppo_corto"}
        if dati.get("buona_fede") is not True:
            return {"errore": "buona_fede_richiesta"}
        nome, email = _testo(dati.get("nome"), 120), _email_norm(dati.get("email"))
        if tipo != "minori" and len(nome) < 2:
            return {"errore": "nome_non_valido"}
        if email is None and (tipo != "minori" or dati.get("email")):
            return {"errore": "email_non_valida"}
        return {"tipo": tipo, "dove": dove, "motivo": motivo, "nome": nome, "email": email or "",
                "lingua": dati.get("lang") if dati.get("lang") in LINGUE else "en"}

    def registra(self, dati: Dict[str, Any]) -> Dict[str, Any]:
        """Scrive la segnalazione. Ritorna {'ok', 'id', 'email', 'lingua'} o {'errore'}."""
        s = self.leggi(dati)
        if "errore" in s:
            return s
        adesso, ident = self._now(), "SGN-" + secrets.token_hex(5).upper()
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            if con.execute("SELECT COUNT(*) FROM segnalazioni WHERE ts > ?",
                           (adesso - 86400,)).fetchone()[0] >= MAX_GIORNO:
                con.execute("ROLLBACK")
                return {"errore": "riprova_piu_tardi"}
            con.execute("INSERT INTO segnalazioni (id, tipo, dove, motivo, nome, email, lingua, ts) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (ident, s["tipo"], s["dove"], s["motivo"], s["nome"], s["email"],
                         s["lingua"], adesso))
            con.execute("COMMIT")
            return {"ok": True, "id": ident, "email": s["email"], "lingua": s["lingua"]}
        finally:
            con.close()

    def elenco(self, *, limite: int = 200) -> List[Dict[str, Any]]:
        """Per l'admin: prima le aperte, dalla piu' vecchia (chi aspetta da piu' tempo)."""
        con = self._apri()
        try:
            return [dict(r) for r in con.execute(
                "SELECT * FROM segnalazioni ORDER BY stato <> 'aperta', "
                "CASE WHEN stato='aperta' THEN ts ELSE -ts END LIMIT ?",
                (max(1, min(int(limite), 500)),))]
        finally:
            con.close()

    def una(self, ident: Any) -> Optional[Dict[str, Any]]:
        con = self._apri()
        try:
            r = con.execute("SELECT * FROM segnalazioni WHERE id=?", (str(ident),)).fetchone()
            return dict(r) if r is not None else None
        finally:
            con.close()

    def decidi(self, ident: Any, esito: Any, motivazione: Any, ferma: str = "") -> bool:
        """Una decisione sola: due clic insieme, ne vince uno. False = non era piu' aperta.
        `ferma`: lo slug dell'annuncio che da adesso solo l'admin rimette online."""
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                vinta = con.execute(
                    "UPDATE segnalazioni SET stato=?, motivazione=?, decisa_ts=? "
                    "WHERE id=? AND stato='aperta'",
                    (str(esito), str(motivazione), self._now(), str(ident))).rowcount == 1
                if vinta and ferma:
                    con.execute("INSERT OR REPLACE INTO annunci_fermi (slug, segnalazione, ts) "
                                "VALUES (?,?,?)", (ferma, str(ident), self._now()))
            except Exception:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
            return vinta
        finally:
            con.close()

    def fermo(self, slug: Any) -> Optional[str]:
        """Il numero della segnalazione che tiene fermo l'annuncio, o None. Non si legge = SOLLEVA."""
        con = self._apri()
        try:
            r = con.execute("SELECT segnalazione FROM annunci_fermi WHERE slug=?",
                            (str(slug),)).fetchone()
            return r[0] if r is not None else None
        finally:
            con.close()

    def libera(self, slug: Any) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("DELETE FROM annunci_fermi WHERE slug=?", (str(slug),))
        finally:
            con.close()

    def cancella_scadute(self) -> int:
        """Le decise da oltre `GIORNI_CONSERVAZIONE`. Una aperta non si cancella mai."""
        con = self._apri()
        try:
            with con:
                n = con.execute(
                    "DELETE FROM segnalazioni WHERE stato <> 'aperta' AND decisa_ts < ?",
                    (self._now() - GIORNI_CONSERVAZIONE * 86400,)).rowcount
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")     # se no i byte restano nel -wal
            return n
        finally:
            con.close()


def crea_segnalazioni(percorso: str, *, orologio: Any = None) -> Segnalazioni:
    def apri() -> sqlite3.Connection:
        # righe per nome: si dice QUI, perche' sull'involucro della memoria condivisa non arriva
        con = sqlite3.connect(percorso, timeout=30, isolation_level=None,
                              check_same_thread=percorso != ":memory:")
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA secure_delete=ON")      # nome ed email di chi segnala: via anche dai byte
        return con
    if percorso == ":memory:":
        unica = apri()
        return Segnalazioni(lambda: _ConnCondivisa(unica), orologio=orologio)  # type: ignore[arg-type,return-value]
    return Segnalazioni(apri, orologio=orologio)


# ── I TESTI, in 8 lingue (li legge la guardia: ogni chiave in ogni lingua) ──────────────────
TESTI: Dict[str, Dict[str, str]] = {
    "titolo": {"it": "Contatti", "en": "Contact us", "es": "Contacto", "fr": "Contact",
               "de": "Kontakt", "pt": "Contactos", "ja": "お問い合わせ", "zh": "联系我们"},
    "scrivici": {
        "it": "Scrivici per email: ti risponde una persona. Se hai una prenotazione, indica il codice BVIP che trovi sul voucher.",
        "en": "Email us: a person will reply. If you have a booking, include the BVIP code shown on your voucher.",
        "es": "Escríbenos por email: te responde una persona. Si tienes una reserva, indica el código BVIP de tu voucher.",
        "fr": "Écrivez-nous par e-mail : une personne vous répondra. Si vous avez une réservation, indiquez le code BVIP de votre voucher.",
        "de": "Schreiben Sie uns per E-Mail: Ein Mensch antwortet. Wenn Sie eine Buchung haben, nennen Sie den BVIP-Code auf Ihrem Voucher.",
        "pt": "Escreve-nos por email: responde uma pessoa. Se tens uma reserva, indica o código BVIP do teu voucher.",
        "ja": "メールでお問い合わせください。担当者が返信します。ご予約がある場合は、バウチャーに記載のBVIPコードをお書きください。",
        "zh": "请发送电子邮件给我们，将由工作人员回复。如果您有预订，请注明凭证上的 BVIP 代码。"},
    "punto": {
        "it": "Questo è il punto di contatto unico per utenti e autorità (Reg. UE 2022/2065, artt. 11 e 12). Lingue: italiano e inglese.",
        "en": "This is the single point of contact for users and authorities (Regulation (EU) 2022/2065, Arts. 11 and 12). Languages: Italian and English.",
        "es": "Este es el punto único de contacto para usuarios y autoridades (Reglamento (UE) 2022/2065, arts. 11 y 12). Idiomas: italiano e inglés.",
        "fr": "Ceci est le point de contact unique pour les utilisateurs et les autorités (règlement (UE) 2022/2065, art. 11 et 12). Langues : italien et anglais.",
        "de": "Dies ist die zentrale Kontaktstelle für Nutzer und Behörden (Verordnung (EU) 2022/2065, Art. 11 und 12). Sprachen: Italienisch und Englisch.",
        "pt": "Este é o ponto único de contacto para utilizadores e autoridades (Regulamento (UE) 2022/2065, arts. 11.º e 12.º). Línguas: italiano e inglês.",
        "ja": "これは利用者および当局のための単一の連絡窓口です（EU規則2022/2065 第11条・第12条）。対応言語：イタリア語、英語。",
        "zh": "这是面向用户和主管机关的唯一联络点（欧盟第 2022/2065 号条例第 11、12 条）。语言：意大利语和英语。"},
    "gestore": {"it": "Chi gestisce il sito", "en": "Who runs this site", "es": "Quién gestiona el sitio",
                "fr": "Qui gère ce site", "de": "Betreiber der Website", "pt": "Quem gere o site",
                "ja": "サイト運営者", "zh": "网站运营者"},
    "s_titolo": {"it": "Segnala un contenuto illegale", "en": "Report illegal content",
                 "es": "Denunciar contenido ilegal", "fr": "Signaler un contenu illégal",
                 "de": "Rechtswidrige Inhalte melden", "pt": "Denunciar conteúdo ilegal",
                 "ja": "違法コンテンツの報告", "zh": "举报非法内容"},
    "s_intro": {
        "it": "Se un annuncio ti sembra una truffa o contro la legge, dillo qui. Lo guarda una persona e ti scriviamo cosa abbiamo deciso.",
        "en": "If a listing looks like a scam or breaks the law, tell us here. A person reviews it and we write to you with our decision.",
        "es": "Si un anuncio te parece una estafa o ilegal, dínoslo aquí. Lo revisa una persona y te escribimos lo que hemos decidido.",
        "fr": "Si une annonce vous semble frauduleuse ou illégale, dites-le-nous ici. Une personne l’examine et nous vous écrivons notre décision.",
        "de": "Wenn ein Inserat nach Betrug aussieht oder gegen das Gesetz verstößt, melden Sie es hier. Ein Mensch prüft es, und wir teilen Ihnen die Entscheidung mit.",
        "pt": "Se um anúncio te parece uma burla ou ilegal, diz-nos aqui. Uma pessoa analisa e escrevemos-te o que decidimos.",
        "ja": "詐欺や違法と思われる掲載があれば、こちらからお知らせください。担当者が確認し、決定をメールでお伝えします。",
        "zh": "如果您认为某房源涉嫌欺诈或违法，请在此告知。工作人员会审核，并以邮件告知处理决定。"},
    "f_tipo": {"it": "Di che cosa si tratta", "en": "What is it about", "es": "De qué se trata",
               "fr": "De quoi s’agit-il", "de": "Worum geht es", "pt": "De que se trata",
               "ja": "内容の種類", "zh": "举报类型"},
    "t_truffa": {"it": "Truffa", "en": "Scam", "es": "Estafa", "fr": "Escroquerie", "de": "Betrug",
                 "pt": "Burla", "ja": "詐欺", "zh": "诈骗"},
    "t_annuncio_falso": {"it": "La casa non esiste o non è di chi la affitta",
                         "en": "The property does not exist or is not the host’s to rent",
                         "es": "El alojamiento no existe o no es de quien lo alquila",
                         "fr": "Le logement n’existe pas ou n’appartient pas à celui qui le loue",
                         "de": "Die Unterkunft existiert nicht oder darf vom Anbieter nicht vermietet werden",
                         "pt": "O alojamento não existe ou não é de quem o arrenda",
                         "ja": "物件が存在しない、または貸す権利がない", "zh": "房源不存在或房东无权出租"},
    "t_codice_mancante": {"it": "Codice di registrazione (CIN) mancante o falso",
                          "en": "Missing or false registration code (CIN)",
                          "es": "Código de registro (CIN) ausente o falso",
                          "fr": "Code d’enregistrement (CIN) absent ou faux",
                          "de": "Registrierungscode (CIN) fehlt oder ist falsch",
                          "pt": "Código de registo (CIN) em falta ou falso",
                          "ja": "登録番号（CIN）がない、または虚偽", "zh": "登记代码（CIN）缺失或虚假"},
    "t_discriminazione": {"it": "Discriminazione o odio", "en": "Discrimination or hate",
                          "es": "Discriminación u odio", "fr": "Discrimination ou haine",
                          "de": "Diskriminierung oder Hass", "pt": "Discriminação ou ódio",
                          "ja": "差別・ヘイト", "zh": "歧视或仇恨"},
    "t_minori": {"it": "Abuso di minori (nome ed email facoltativi)",
                 "en": "Child abuse (name and email optional)",
                 "es": "Abuso de menores (nombre y email opcionales)",
                 "fr": "Abus sur mineurs (nom et e-mail facultatifs)",
                 "de": "Missbrauch von Minderjährigen (Name und E-Mail freiwillig)",
                 "pt": "Abuso de menores (nome e email facultativos)",
                 "ja": "児童虐待（氏名・メールは任意）", "zh": "侵害未成年人（姓名和邮箱可不填）"},
    "t_altro": {"it": "Altro", "en": "Other", "es": "Otro", "fr": "Autre", "de": "Sonstiges",
                "pt": "Outro", "ja": "その他", "zh": "其他"},
    "f_dove": {"it": "Indirizzo della pagina (copialo dal browser)", "en": "Page address (copy it from the browser)",
               "es": "Dirección de la página (cópiala del navegador)", "fr": "Adresse de la page (copiez-la depuis le navigateur)",
               "de": "Adresse der Seite (aus dem Browser kopieren)", "pt": "Endereço da página (copia-o do navegador)",
               "ja": "ページのアドレス（ブラウザからコピー）", "zh": "页面地址（从浏览器复制）"},
    "f_motivo": {"it": "Perché pensi che sia illegale", "en": "Why you think it is illegal",
                 "es": "Por qué crees que es ilegal", "fr": "Pourquoi pensez-vous que c’est illégal",
                 "de": "Warum halten Sie es für rechtswidrig", "pt": "Porque achas que é ilegal",
                 "ja": "違法だと思う理由", "zh": "您认为其违法的理由"},
    "f_nome": {"it": "Nome e cognome", "en": "Full name", "es": "Nombre y apellidos", "fr": "Nom et prénom",
               "de": "Vor- und Nachname", "pt": "Nome completo", "ja": "氏名", "zh": "姓名"},
    "f_email": {"it": "Email", "en": "Email", "es": "Email", "fr": "E-mail", "de": "E-Mail",
                "pt": "Email", "ja": "メールアドレス", "zh": "电子邮箱"},
    "f_fede": {"it": "Dichiaro in buona fede che quanto ho scritto è esatto e completo.",
               "en": "I declare in good faith that what I have written is accurate and complete.",
               "es": "Declaro de buena fe que lo que he escrito es exacto y completo.",
               "fr": "Je déclare de bonne foi que ce que j’ai écrit est exact et complet.",
               "de": "Ich erkläre in gutem Glauben, dass meine Angaben richtig und vollständig sind.",
               "pt": "Declaro de boa-fé que o que escrevi é exato e completo.",
               "ja": "記載内容が正確かつ完全であることを誠実に表明します。", "zh": "本人善意声明所填内容准确、完整。"},
    "f_invia": {"it": "Invia la segnalazione", "en": "Send the report", "es": "Enviar la denuncia",
                "fr": "Envoyer le signalement", "de": "Meldung senden", "pt": "Enviar a denúncia",
                "ja": "報告を送信", "zh": "提交举报"},
    "dati": {
        "it": "Usiamo questi dati solo per esaminare la segnalazione, come chiede la legge, e li cancelliamo {giorni} giorni dopo la decisione. L’host non riceve il tuo nome.",
        "en": "We use this data only to review the report, as the law requires, and delete it {giorni} days after the decision. The host does not receive your name.",
        "es": "Usamos estos datos solo para examinar la denuncia, como exige la ley, y los borramos {giorni} días después de la decisión. El anfitrión no recibe tu nombre.",
        "fr": "Nous utilisons ces données uniquement pour examiner le signalement, comme l’exige la loi, et les supprimons {giorni} jours après la décision. L’hôte ne reçoit pas votre nom.",
        "de": "Wir verwenden diese Daten nur zur gesetzlich vorgeschriebenen Prüfung der Meldung und löschen sie {giorni} Tage nach der Entscheidung. Der Gastgeber erfährt Ihren Namen nicht.",
        "pt": "Usamos estes dados só para analisar a denúncia, como a lei exige, e apagamo-los {giorni} dias depois da decisão. O anfitrião não recebe o teu nome.",
        "ja": "このデータは法律に基づく報告の審査にのみ使用し、決定から{giorni}日後に削除します。ホストにお名前は伝わりません。",
        "zh": "这些数据仅用于依法审核举报，并在作出决定 {giorni} 天后删除。房东不会收到您的姓名。"},
    "ok": {"it": "Ricevuta. Il numero della segnalazione è {id}.", "en": "Received. Your report number is {id}.",
           "es": "Recibida. El número de la denuncia es {id}.", "fr": "Reçu. Le numéro du signalement est {id}.",
           "de": "Eingegangen. Die Nummer Ihrer Meldung ist {id}.", "pt": "Recebida. O número da denúncia é {id}.",
           "ja": "受け付けました。報告番号は {id} です。", "zh": "已收到。举报编号为 {id}。"},
    "err_campi": {
        "it": "Controlla i campi: servono l’indirizzo della pagina, il motivo (almeno 20 caratteri), nome, email e la spunta.",
        "en": "Check the fields: we need the page address, the reason (at least 20 characters), name, email and the tick.",
        "es": "Revisa los campos: hacen falta la dirección de la página, el motivo (al menos 20 caracteres), nombre, email y la casilla.",
        "fr": "Vérifiez les champs : il faut l’adresse de la page, le motif (au moins 20 caractères), le nom, l’e-mail et la case cochée.",
        "de": "Prüfen Sie die Felder: Seitenadresse, Grund (mindestens 20 Zeichen), Name, E-Mail und das Häkchen sind nötig.",
        "pt": "Verifica os campos: são precisos o endereço da página, o motivo (pelo menos 20 caracteres), nome, email e a caixa marcada.",
        "ja": "入力内容をご確認ください。ページのアドレス、理由（20文字以上）、氏名、メール、チェックが必要です。",
        "zh": "请检查各字段：需要页面地址、理由（至少 20 个字符）、姓名、邮箱并勾选声明。"},
    "err_riprova": {
        "it": "Non siamo riusciti a salvarla: riprova fra qualche minuto, o scrivici per email.",
        "en": "We could not save it: try again in a few minutes, or email us.",
        "es": "No hemos podido guardarla: inténtalo en unos minutos o escríbenos por email.",
        "fr": "Nous n’avons pas pu l’enregistrer : réessayez dans quelques minutes ou écrivez-nous.",
        "de": "Wir konnten sie nicht speichern: Versuchen Sie es in einigen Minuten erneut oder schreiben Sie uns.",
        "pt": "Não conseguimos guardá-la: tenta daqui a uns minutos ou escreve-nos por email.",
        "ja": "保存できませんでした。数分後にもう一度お試しいただくか、メールでご連絡ください。",
        "zh": "未能保存：请几分钟后重试，或发送电子邮件给我们。"},
    "home": {"it": "Torna alla pagina iniziale", "en": "Back to the home page", "es": "Volver al inicio",
             "fr": "Retour à l’accueil", "de": "Zur Startseite", "pt": "Voltar ao início",
             "ja": "トップページへ", "zh": "返回首页"},
    # ── email a chi segnala (art. 16 par. 4 e 5) e all'host (art. 17) ──
    "m_ricevuta_ogg": {"it": "Segnalazione {id} ricevuta", "en": "Report {id} received", "es": "Denuncia {id} recibida",
                       "fr": "Signalement {id} reçu", "de": "Meldung {id} eingegangen", "pt": "Denúncia {id} recebida",
                       "ja": "報告 {id} を受け付けました", "zh": "已收到举报 {id}"},
    "m_ricevuta": {
        "it": "Abbiamo ricevuto la tua segnalazione. La esamina una persona e ti scriviamo la decisione.",
        "en": "We have received your report. A person will review it and we will write to you with the decision.",
        "es": "Hemos recibido tu denuncia. La examina una persona y te escribiremos la decisión.",
        "fr": "Nous avons reçu votre signalement. Une personne l’examine et nous vous écrirons la décision.",
        "de": "Wir haben Ihre Meldung erhalten. Ein Mensch prüft sie, und wir teilen Ihnen die Entscheidung mit.",
        "pt": "Recebemos a tua denúncia. Uma pessoa analisa-a e escrevemos-te a decisão.",
        "ja": "ご報告を受け付けました。担当者が確認し、決定をお知らせします。",
        "zh": "我们已收到您的举报。工作人员将进行审核，并以邮件告知决定。"},
    "m_esito_ogg": {"it": "Segnalazione {id}: la decisione", "en": "Report {id}: our decision",
                    "es": "Denuncia {id}: la decisión", "fr": "Signalement {id} : la décision",
                    "de": "Meldung {id}: die Entscheidung", "pt": "Denúncia {id}: a decisão",
                    "ja": "報告 {id}：決定のお知らせ", "zh": "举报 {id}：处理决定"},
    "m_accolta": {"it": "Abbiamo accolto la tua segnalazione. Motivo:", "en": "We have upheld your report. Reason:",
                  "es": "Hemos aceptado tu denuncia. Motivo:", "fr": "Nous avons retenu votre signalement. Motif :",
                  "de": "Wir haben Ihrer Meldung stattgegeben. Grund:", "pt": "Aceitámos a tua denúncia. Motivo:",
                  "ja": "ご報告を認めました。理由：", "zh": "我们已采纳您的举报。理由："},
    "m_respinta": {"it": "Non abbiamo accolto la tua segnalazione. Motivo:", "en": "We have not upheld your report. Reason:",
                   "es": "No hemos aceptado tu denuncia. Motivo:", "fr": "Nous n’avons pas retenu votre signalement. Motif :",
                   "de": "Wir haben Ihrer Meldung nicht stattgegeben. Grund:", "pt": "Não aceitámos a tua denúncia. Motivo:",
                   "ja": "ご報告は認められませんでした。理由：", "zh": "我们未采纳您的举报。理由："},
    "m_host_ogg": {"it": "Il tuo annuncio «{slug}» è stato sospeso", "en": "Your listing “{slug}” has been suspended",
                   "es": "Tu anuncio «{slug}» ha sido suspendido", "fr": "Votre annonce « {slug} » a été suspendue",
                   "de": "Ihr Inserat „{slug}“ wurde gesperrt", "pt": "O teu anúncio «{slug}» foi suspenso",
                   "ja": "掲載「{slug}」が停止されました", "zh": "您的房源“{slug}”已被暂停"},
    "m_host": {
        "it": "Lo ha deciso una persona dopo una segnalazione: l’annuncio non si vede e non si prenota, in tutti i Paesi, finché il problema non è risolto. Motivo:",
        "en": "A person decided this after a report: the listing is hidden and cannot be booked, in every country, until the problem is solved. Reason:",
        "es": "Lo ha decidido una persona tras una denuncia: el anuncio no se ve ni se reserva, en ningún país, hasta que se resuelva el problema. Motivo:",
        "fr": "Une personne l’a décidé après un signalement : l’annonce n’est ni visible ni réservable, dans aucun pays, tant que le problème n’est pas résolu. Motif :",
        "de": "Ein Mensch hat dies nach einer Meldung entschieden: Das Inserat ist in allen Ländern unsichtbar und nicht buchbar, bis das Problem gelöst ist. Grund:",
        "pt": "Uma pessoa decidiu-o após uma denúncia: o anúncio não se vê nem se reserva, em nenhum país, até o problema estar resolvido. Motivo:",
        "ja": "報告を受けて担当者が決定しました。問題が解決するまで、すべての国で掲載は表示されず予約もできません。理由：",
        "zh": "这是工作人员在收到举报后作出的决定：在问题解决之前，该房源在所有国家均不可见且不可预订。理由："},
    "m_ricorso": {
        "it": "Se non sei d’accordo rispondi a questa email: la decisione viene riguardata da una persona. Puoi sempre rivolgerti al giudice.",
        "en": "If you disagree, reply to this email: a person will look at the decision again. You can always go to court.",
        "es": "Si no estás de acuerdo, responde a este email: una persona revisará la decisión. Siempre puedes acudir a los tribunales.",
        "fr": "Si vous n’êtes pas d’accord, répondez à cet e-mail : une personne réexaminera la décision. Vous pouvez toujours saisir le tribunal.",
        "de": "Wenn Sie nicht einverstanden sind, antworten Sie auf diese E-Mail: Ein Mensch prüft die Entscheidung erneut. Der Rechtsweg steht Ihnen immer offen.",
        "pt": "Se não concordas, responde a este email: uma pessoa volta a analisar a decisão. Podes sempre recorrer ao tribunal.",
        "ja": "ご不服の場合は、このメールに返信してください。担当者が決定を再検討します。裁判所に訴えることもできます。",
        "zh": "如有异议，请回复此邮件：工作人员将重新审查该决定。您也可以随时诉诸法院。"},
}


def testo(chiave: str, lingua: Any) -> str:
    voci = TESTI[chiave]
    return voci.get(lingua) or voci["en"]


def corpo_email(lingua: Any, chiavi: List[str], motivazione: str = "") -> str:
    """Il testo dell'email: le frasi fisse e, dopo la prima, la motivazione di chi ha deciso."""
    righe = ["<p>%s</p>" % _html.escape(testo(k, lingua)) for k in chiavi]
    if motivazione:
        righe.insert(1, "<p style=\"white-space:pre-line\"><strong>%s</strong></p>"
                     % _html.escape(motivazione))
    return "<div style=\"font-family:sans-serif;max-width:480px\">%s</div>" % "".join(righe)


def pagina_contatti_html(lingua: Any, gestore: Dict[str, str]) -> str:
    """La pagina `/contatti`: email, dati del gestore (D.Lgs. 70/2003 art. 7) e modulo."""
    lng = lingua if lingua in LINGUE else "en"

    def t(chiave: str) -> str:
        return _html.escape(testo(chiave, lng))
    e = _html.escape
    mail = e(gestore["email"])
    dati = [e(gestore["ragione_sociale"]), e(gestore["indirizzo"]), "P.IVA " + e(gestore["piva"])]
    if gestore.get("rea"):
        dati.append("REA " + e(gestore["rea"]))
    lingue = "".join("<a href=\"/contatti?lang=%s\"%s>%s</a>" % (
        x, " aria-current=\"page\"" if x == lng else "", x.upper()) for x in LINGUE)
    opzioni = "".join("<option value=\"%s\">%s</option>" % (x, t("t_" + x)) for x in TIPI)
    # nel copione i testi passano da JSON: le entita' HTML li' non si decodificano
    txt = json.dumps({k: testo(k, lng) for k in ("ok", "err_campi", "err_riprova")}
                     | {"lng": lng}, ensure_ascii=True).replace("</", "<\\/")
    return """<!DOCTYPE html><html lang="%s"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>%s · BookinVIP</title>
<style>body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;background:#f4f6fb;color:#1e2b45;margin:0;line-height:1.6}
main{max-width:640px;margin:0 auto;padding:1.2rem}section{background:#fff;border-radius:1rem;padding:1.3rem;margin:1rem 0;box-shadow:0 6px 18px rgba(20,40,80,.07)}
nav a{margin-right:.7rem;color:#1e3c72}nav a[aria-current]{font-weight:800;text-decoration:none}h1{color:#0f4c3a}h2{font-size:1.15rem;margin-top:0;color:#0f4c3a}
label{display:block;font-weight:600;margin:.8rem 0 .2rem}input,select,textarea{width:100%%;box-sizing:border-box;padding:.6rem;border:1px solid #8a97ad;border-radius:.6rem;font:inherit}
.fede{display:flex;gap:.6rem;align-items:flex-start;font-weight:400}.fede input{width:auto;margin-top:.4rem}
button{margin-top:1rem;width:100%%;padding:.8rem;border:0;border-radius:.8rem;background:#0f4c3a;color:#fff;font:inherit;font-weight:700;cursor:pointer}
.nota{font-size:.88rem;color:#4a5b7a}#esito{font-weight:700;margin-top:.8rem}a{color:#1e3c72}</style></head><body><main>
<nav>%s</nav><h1>%s</h1>
<section><p>%s</p><p><a href="mailto:%s">%s</a></p><p class="nota">%s</p></section>
<section><h2>%s</h2><p>%s</p></section>
<section id="segnala"><h2>%s</h2><p>%s</p>
<form id="f" method="post" novalidate>
<label for="tipo">%s</label><select id="tipo">%s</select>
<label for="dove">%s</label><input id="dove" maxlength="500">
<label for="motivo">%s</label><textarea id="motivo" rows="5" maxlength="4000"></textarea>
<label for="nome">%s</label><input id="nome" maxlength="120" autocomplete="name">
<label for="email">%s</label><input id="email" type="email" maxlength="254" autocomplete="email">
<label class="fede"><input id="fede" type="checkbox"><span>%s</span></label>
<button id="invia" type="submit">%s</button><div id="esito" role="status"></div><p class="nota">%s</p></form></section>
<p><a href="/">%s</a></p></main>
<script>(function(){var TXT=%s;function el(i){return document.getElementById(i);}
var p=new URLSearchParams(location.search).get('annuncio');if(p)el('dove').value=p;
el('f').onsubmit=async function(ev){ev.preventDefault();var b=el('invia'),m=el('esito');b.disabled=true;m.textContent='';
function dice(t,ok){m.style.color=ok?'#155724':'#b00020';m.textContent=t;}
try{var r=await fetch('/api/segnalazioni',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(
{tipo:el('tipo').value,dove:el('dove').value,motivo:el('motivo').value,nome:el('nome').value,email:el('email').value,buona_fede:el('fede').checked,lang:TXT.lng})});
if(r.status===201){var d=await r.json();dice(TXT.ok.replace('{id}',d.id),true);el('f').reset();}
else dice(r.status===422?TXT.err_campi:TXT.err_riprova,false);
}catch(_){dice(TXT.err_riprova,false);}b.disabled=false;};})();</script></body></html>""" % (
        lng, t("titolo"), lingue, t("titolo"), t("scrivici"), mail, mail, t("punto"), t("gestore"),
        "<br>".join(dati), t("s_titolo"), t("s_intro"), t("f_tipo"), opzioni, t("f_dove"),
        t("f_motivo"), t("f_nome"), t("f_email"), t("f_fede"), t("f_invia"),
        t("dati").replace("{giorni}", str(GIORNI_CONSERVAZIONE)), t("home"), txt)
