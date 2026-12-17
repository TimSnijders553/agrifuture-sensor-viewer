# Online zetten op de VPS (agrifuturebulgaria.nl)

In de online versie leest de **browser** de Arduino uit via USB (Web Serial) en stuurt de
gegevens naar de server. Op de laptops op school hoeft niets geïnstalleerd te worden:
inloggen op https://agrifuturebulgaria.nl, Arduino inpluggen, klaar.

## 0. DNS (eenmalig, bij je domeinregistrar)

| Type | Naam | Waarde |
|------|------|--------|
| A    | `agrifuturebulgaria.nl` (of `@`) | `51.254.141.53` |
| A    | `www` | `51.254.141.53` |

Controleer op je pc of het werkt: `nslookup agrifuturebulgaria.nl` → moet `51.254.141.53` geven.
Zonder juiste DNS installeert het script wel alles, maar kan het nog geen HTTPS-certificaat aanvragen.

## 1. Bestand naar de VPS (PowerShell op je pc)

```powershell
scp "$HOME\Downloads\agrifuture-sensor-viewer-online.tar.gz" JOUWGEBRUIKER@51.254.141.53:~/
ssh JOUWGEBRUIKER@51.254.141.53
```

## 2. Installeren (op de VPS)

```bash
tar xzf agrifuture-sensor-viewer-online.tar.gz
cd arduino-sensor-viewer
sudo bash deploy/install-vps.sh
```

Het script vraagt:
1. eventueel het **root-wachtwoord van MariaDB/MySQL** (alleen als inloggen zonder wachtwoord niet lukt);
2. het **eerste admin-account**: gebruikersnaam, schoolnummer en wachtwoord (minimaal 10 tekens);
3. een **e-mailadres** voor meldingen over het HTTPS-certificaat (mag leeg).

Daarna: open **https://agrifuturebulgaria.nl** in Chrome, Edge of Firefox op een computer.

## Wat het script wel en niet doet

Het voegt alleen eigen onderdelen toe:
- programma in `/opt/agrifuture-sensors` (draait als gebruiker `sensorviewer`);
- service `agrifuture-sensors` (start automatisch na een herstart van de VPS);
- database `esp32_sensors` met gebruiker `esp32_recorder`, die alleen bij die database kan;
- Nginx-site `zz-agrifuturebulgaria.nl` + Let's Encrypt-certificaat voor dit domein.

Je andere websites, hun databases en certificaten worden niet aangeraakt. De nieuwe site wordt
als laatste geladen, dus bezoeken via het IP-adres komen nog op dezelfde plek uit als nu.
Geeft Nginx een fout op de nieuwe site, dan haalt het script hem meteen weer weg.

Het script stopt zonder iets te veranderen als de server geen Nginx gebruikt, Plesk heeft,
of Python ouder dan 3.9 heeft (Ubuntu 22.04+ / Debian 11+ is nodig).

## Updaten

Nieuwe versie uploaden, uitpakken, en hetzelfde script nog eens draaien. Metingen, accounts
en het certificaat blijven staan.

## Handig

```bash
sudo systemctl status agrifuture-sensors     # draait het?
sudo journalctl -u agrifuture-sensors -f     # logboek live volgen
sudo systemctl restart agrifuture-sensors    # herstarten
```

## Gebruik op school

- Werkt in **Chrome, Edge en Firefox (versie 151+) op een computer**. Niet op iPad/iPhone of in Safari.
- De eerste keer: klik **Find Arduino** en kies het board in het venster van de browser.
  Daarna verbindt de pagina automatisch zodra het board wordt ingeplugd.
- Laat het tabblad open zolang er gemeten wordt; sluiten = opnemen stopt.
- Sluit de Seriële Monitor van de Arduino IDE; maar één programma tegelijk kan de poort openen.
- Wachtwoorden zijn online niet zichtbaar voor admins (alleen opnieuw instellen kan).
