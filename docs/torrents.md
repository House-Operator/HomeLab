# Torrent indexers

Prowlarr **3.1.0** (the version pinned in `k8s/apps/media/media-stack/values.yaml`) ships 663 indexer definitions. This page is the result of looking at **all** of them:

| | Definitions | What happens |
|---|---|---|
| No account (public; includes `comicat` and `miobt`, which Prowlarr calls semi-private but which have no login) | 85 | **enabled** by arr-bootstrap (68 that passed a live test, 7 of them were enabled before; 17 more did not work), the rest listed under [tested, not enabled](#tested-and-not-enabled) |
| Needs an account (private / semi-private, API key, cookie ...) | 549 | **not enabled**: listed below, pick the ones you want |
| Generic or self-hosted (RSS feed, Torznab, TorrentPotato, bitmagnet) | 8 | need a URL you provide, see [below](#needs-more-than-an-account) |
| Usenet | 21 | out of scope (no usenet client in this stack) |

Which tracker is added, and with which priority, is `bootstrap.indexers` in `values.yaml`. Prowlarr syncs them to Sonarr and Radarr (only the categories each app can use).

## Enabled: no account needed (68)

Created by arr-bootstrap, at most 15 per 10-minute run (so about five runs after the merge). Tested 2026-12-13 from the home network. The sites marked **(FlareSolverr)** below go through the FlareSolverr proxy: they answer a burst of requests with a Cloudflare challenge ("blocked by CloudFlare Protection"), which FlareSolverr (a headless Chrome) solves; the others never needed it. If another site starts to fail like that, add `flaresolverr: true` to its entry in `values.yaml`.

- **Priority**: Bulgarian trackers first (p2pbg 10, AlaBala 12, Zamunda LIFE 15), everything else 25, and the non-English trackers (marked **40** below) behind them: on equal quality and score Sonarr/Radarr compare the indexer priority before the seeders.
- **Movies/TV categories = no**: the tracker is about anime, music, software, adult content ... Sonarr and Radarr never query it, it only serves searches you start in Prowlarr itself. Remove its line from `values.yaml` if you do not want it at all.

| Definition | Language | Site | Priority | Movies/TV categories | About |
|---|---|---|---|---|---|
| `zamundalife` | Bulgarian | https://zamunda.life | 15 | yes | Zamunda LIFE is a BULGARIAN Public Torrent Archive for MOVIES / TV / GENERAL |
| `1337x` (FlareSolverr) | English | https://1337x.to | 25 | yes | 1337x is a Public torrent site that offers verified torrent downloads |
| `animetosho-xyz` | English | https://animetosho.net | 25 | yes | Anime Tosho is a Public Torrent Tracker for ANIME |
| `bangumi-moe` | English | https://bangumi.moe | 25 | yes | Bangumi Moe is a Public torrent site for ANIME |
| `blueroms` | English | https://www.blueroms.ws | 25 | no | BlueRoms is a Public Torrent Tracker for ROMS |
| `btetree` (FlareSolverr) | English | https://bt.etree.org | 25 | no | BT.etree is a Public Tracker dedicated to Bootleg FLAC MUSIC |
| `crackingpatching` | English | https://crackingpatching.com | 25 | no | CrackingPatching is a Public tracker for Software and Apps |
| `damagnet` (FlareSolverr) | English | https://damag.net | 25 | no | DaMagNet is a Public DHT Crawler |
| `ehentai` | English | https://e-hentai.org | 25 | yes | E-Hentai is a Public site for Hentai doujinshi, manga. |
| `extratorrent-st` (FlareSolverr) | English | https://extratorrent.st | 25 | yes | ExtraTorrent.st is a Public tracker for MOVIE / TV / GENERAL magnets |
| `eztv` (FlareSolverr) | English | https://eztvx.to | 25 | yes | EZTV is a Public torrent site for TV shows |
| `filemood` | English | https://filemood.com | 25 | no | FileMood is a Public BitTorrent DHT search engine. |
| `freejavtorrent` | English | https://www.freejavtorrent.com | 25 | no | Free JAV Torrent is a Public tracker for Asian 3X (JAV) |
| `kickasstorrents-to` (FlareSolverr) | English | https://kickass.torrentbay.st | 25 | yes | kickasstorrents.to is a Public KickAssTorrent clone for MOVIES / TV / GENERAL |
| `Knaben` | English | https://knaben.org | 25 | yes | Knaben is a Public torrent meta-search engine |
| `limetorrents` | English | https://www.limetorrents.fun | 25 | yes | LimeTorrents is a Public general torrent index with mostly verified torrents |
| `linuxtracker` | English | https://linuxtracker.org | 25 | no | LinuxTracker is a Public Linux ISO Torrent Repository |
| `mactorrentsdownload` | English | https://www.torrentmac.net | 25 | no | Mac Torrents Download is a Public tracker for Mac software |
| `magnetdownload` | English | https://www.magnetdownload.com | 25 | no | MagnetDownload is a Public DHT Crawler |
| `mixtapetorrent` | English | http://www.mixtapetorrent.com | 25 | no | MixtapeTorrent is a Public Music site for MixTapes |
| `mypornclub` | English | https://myporn.club | 25 | no | MyPornClub is a Public Torrent Tracker for 3X |
| `nipponsei` | English | https://nipponsei.minglong.org | 25 | no | Nipponsei is a Public site for MUSIC fresh from JAPAN |
| `nyaasi` | English | https://nyaa.si | 25 | yes | Nyaa is a Public torrent site focused on Eastern ASIAN media including anime, manga, literature and music |
| `onejav` (FlareSolverr) | English | https://onejav.com | 25 | no | OneJAV is a Public tracker for ASIAN 3X (JAV) |
| `pandacd` | English | https://pandacd.io | 25 | no | PandaCD is a Public Tracker for MUSIC (Creative Commons and artist-permitted content) |
| `plugintorrent` | English | https://plugintorrent.com | 25 | no | plugintorrent is a Public site for AUDIO apps, plugins and samples |
| `pornxlab` | English | https://www.pornxlab.com | 25 | no | PornXLab is a Public tracker for 3X |
| `sexypics` (FlareSolverr) | English | https://www.sexy-pics.us | 25 | no | Sexy-Pics is a Public Magnet Links site for 3X MP4 |
| `shanaproject` | English | https://www.shanaproject.com | 25 | yes | Shana Project is a Public torrent site for ANIME |
| `showrss` | English | https://showrss.info | 25 | yes | showRSS is a service that allows you to keep track of your favorite TV shows |
| `skidrowrepack` (FlareSolverr) | English | https://skidrowrepack.com | 25 | no | SkidrowRepack is a Public Torrent Tracker for GAMES |
| `SubsPlease` | English | https://subsplease.org | 25 | yes | SubsPlease - A better HorribleSubs/Erai replacement |
| `sukebeinyaasi` | English | https://sukebei.nyaa.si | 25 | no | sukebei.nyaa is a Public torrent site focused on adult Eastern ASIAN media including anime, manga, games and … |
| `thepiratebay` | English | https://thepiratebay.org | 25 | yes | The Pirate Bay (TPB) is the galaxy’s most resilient Public BitTorrent site |
| `tokyotosho` | English | https://www.tokyotosho.info | 25 | yes | Tokyo Toshokan is a Public BitTorrent Library for JAPANESE Media |
| `torrentdownload` | English | https://www.torrentdownload.info | 25 | yes | TorrentDownload is a Public torrent meta-search engine |
| `torrentdownloads` (FlareSolverr) | English | https://www.torrentdownloads.pro | 25 | yes | Torrent Downloads (TD) is a Public torrent site for all kinds of content |
| `torrentkitty` | English | https://www.torrentkitty.cam | 25 | no | TorrentKitty is a Public torrent indexer |
| `TorrentsCSV` | English | https://torrents-csv.com | 25 | no | Torrents.csv is a self-hostable open source torrent search engine and database |
| `uindex` (FlareSolverr) | English | https://uindex.org | 25 | yes | Uindex is a Public Torrent Tracker for MOVIES / TV / MUSIC / GENERAL |
| `vstorrent` | English | https://vstorrent.org | 25 | no | VSTorrent is a Public site for AUDIO apps, plugins and samples |
| `vsttorrents` | English | https://vsttorrentz.net | 25 | no | VST Torrentz is a Public site for AUDIO apps, plugins and samples |
| `xxxclub` (FlareSolverr) | English | https://xxxclub.to | 25 | no | XXXClub is a Public torrent site for 3X |
| `yts` | English | https://yts.pw | 25 | yes | YTS is a Public torrent site specialising in HD movies of small size |
| `0magnet` (FlareSolverr) | Chinese | https://16mag.net | 40 | no | ØMagnet is a CHINESE Public tracker for Asian 3X (JAV) |
| `acgrip` | Chinese | https://acg.rip | 40 | yes | ACG.RIP is a CHINESE Public torrent tracker for the latest anime and Japanese related torrents |
| `anibt` | Chinese | https://anibt.net | 40 | yes | Anibt is a CHINESE Public aggregate indexer for ANIME" |
| `comicat` | Chinese | https://www.comicat.org | 40 | yes | comicat is a CHINESE Semi-Private tracker for Anime / Hentai / Manga |
| `mikan` | Chinese | https://mikanani.me | 40 | yes | Mikan is a CHINESE Public torrent tracker for ANIME |
| `miobt` | Chinese | https://miobt.com | 40 | yes | MioBT is a CHINESE Semi-Private torrent index |
| `u3c3` | Chinese | https://u3c3.com | 40 | no | U3C3 is a CHINESE Public tracker focused on 3X Eastern Asian media |
| `dmhy` | Chinese (TW) | https://share.dmhy.org | 40 | yes | dmhy is a TAIWANESE Public magnet tracker for ANIME |
| `torrent9` | French | https://www7.torrent9.to | 40 | yes | Torrent9 is a FRENCH Public site for MOVIES / TV / GENERAL |
| `world-torrent` (FlareSolverr) | French | https://www.darkfox8.cc | 40 | yes | World-torrent is a FRENCH Public site for MOVIES / TV / GENERAL |
| `torrentsome` (FlareSolverr) | Korean | https://torrentsome276.com | 40 | yes | Torrentsome is a KOREAN Public tracker for Korean media. |
| `torrenttip` (FlareSolverr) | Korean | https://torrenttip256.top | 40 | yes | Torrenttip (토렌트팁) is a Public KOREAN tracker for Korean media. |
| `pornotorrent` | Portuguese (BR) | https://pornotorrent.com.br | 40 | no | PornoTorrent is a BRAZILIAN Public Torrent Tracker for 3X |
| `bigfangroup` | Russian | https://bigfangroup.org | 40 | yes | BigFANGroup is a RUSSIAN Public Torrent Tracker for MOVIES / TV |
| `byrutor` | Russian | https://byrutgame.org | 40 | no | Byrutor is a RUSSIAN Public Torrent Tracker for GAMES |
| `catorrent` | Russian | https://catorrent.net | 40 | no | Catorrent is a RUSSIAN Public Torrent Tracker for GAMES |
| `noname-club` | Russian | https://nnmclub.to | 40 | yes | NoNaMe Club (NNM-Club) is a RUSSIAN Public Tracker for MOVIES / TV / MUSIC |
| `opensharing` | Russian | https://opensharing.org | 40 | no | OpenSharing is a RUSSIAN Public Torrent Tracker for 3X |
| `pctorrent` | Russian | https://pc-torrents.games | 40 | no | PC-torrent is a RUSSIAN Public Torrent Tracker for Games |
| `rintornet` | Russian | https://www.rintor.net | 40 | no | RinTor.NeT is a RUSSIAN Public tracker for 3X |
| `rutor` | Russian | https://rutor.info | 40 | yes | RuTor is a RUSSIAN Public site for MOVIES / TV / GENERAL |
| `sosulki` | Russian | https://sosulka.bosk.cc | 40 | no | sosulki is a RUSSIAN Public Torrent Tracker for 3X |
| `torrent-pirat` | Russian | http://www.torrent-pirat.com | 40 | no | torrent-pirat is a RUSSIAN Public Torrent Tracker for 3X |
| `xxxtor` | Russian | https://xxxtor.com | 40 | no | xxxtor is a RUSSIAN Public Torrent Tracker for 3X |

## Tested and not enabled

Public, no account, but they did not work when tested (2026-12-13, with Pi-hole blocking off, a `FlareSolverr` retry for each). Prowlarr would only show them as failing. Retry one by adding it to `bootstrap.indexers` (or in the Prowlarr UI) when you want to look again.

| Definition | Site | Why |
|---|---|---|
| `52bt` | https://is290ll2.529075.xyz | redirects to another domain (the definition is outdated) |
| `Anidex` | https://anidex.info | `anidex.info` resolves to 127.0.0.1 here: check the Pi-hole query log, it may be on a blocklist |
| `anisource` | https://asnet.pw | `asnet.pw` does not resolve (Pi-hole blocklist, or the site is gone) |
| `btdirectory` | https://btmulu.live | unreachable (DNS/SSL) |
| `ebookbay` | https://ebb.la | unreachable (DNS/SSL) |
| `internetarchive` | https://archive.org | passes the test, but adding it to Prowlarr times out (60 s) every time, which would stall each 10-minute bootstrap run |
| `kickasstorrents-ws` | https://kickass.ws | HTTP 404 |
| `magnetcat` | https://magnetcatcat.com | unreachable |
| `magnetissimo` | http://127.0.0.1:4000 | needs your own Magnetissimo instance (the URL is `127.0.0.1:4000`) |
| `megapeer` | https://megapeer.vip | unreachable, also through FlareSolverr |
| `newstudio` | https://newstudio.tv | unreachable (DNS/SSL) |
| `pornrips` | https://pornrips.to | server unavailable |
| `postman` | http://tracker2.postman.i2p | I2P-only tracker (`.i2p`): needs an I2P router |
| `torrentby` | https://torrent.by | unreachable (DNS/SSL) |
| `torrentbyte` | https://torrentbyte.cc | HTTP 403, also through FlareSolverr |
| `torrentproject2` | https://torrentproject.cc | HTTP 404 |
| `vsthouse` | https://vsthouse.ru | redirects to a search page (outdated definition) |

## Needs more than an account

| Definition | Why |
|---|---|
| `Torrent RSS Feed` | generic: you give it the URL of one RSS feed of a tracker you have an account on |
| `Torznab`, `TorrentPotato` | generic: any Torznab / TorrentPotato compatible endpoint (for example a Jackett or another Prowlarr) |
| `bitmagnet` | a self-hosted DHT crawler: it needs your own bitmagnet instance |

## Needs an account (549)

Pick the ones you want and make the account; **nothing below is enabled**. *Login with* is what Prowlarr asks for (read from its definition; some also have a captcha or 2FA step at login). Sites are the ones Prowlarr knows today, many have several mirrors. `semi-private` usually means open registration, `private` means invite or application. The About column is Prowlarr's own description, shortened.

Already wired and waiting only for your account: **p2pbg** (our own definition `p2pbg-homelab`, which replaces the stock `p2pbg` listed here; username + password in `media-credentials`) and **AlaBala** (`alabala-api`, API key in `alabala-key`), see [Adding one](#adding-one). The sections are grouped by keywords in Prowlarr's description of each tracker, so a few are in a neighbouring group.

### Bulgarian (2)

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `alabala-api` | private | Bulgarian | https://alabala.net | API key | AlaBala is a BULGARIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `p2pbg` | private | Bulgarian | https://www.p2pbg.com | username + password | P2PBG is a BULGARIAN Private PAY2DL Torrent Tracker for 0DAY / GENERAL |

### Movies / TV / general (446)

English-language (129):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `0dayfiles-api` | private | English | https://0dayfiles.net | API key | 0DayFiles is a Private Torrent Tracker for 0DAY / GENERAL |
| `3dtorrents` | private | English | http://www.3dtorrents.org | username + password | 3D Torrents (3DT) is a Private Torrent Tracker for 3D HD / BLURAY MOVIES |
| `3dvault-api` | private | English | https://3dvault.org | API key | 3D Vault is a Private Torrent Tracker for 3D MOVIES |
| `4thd` | private | English | https://4thd.xyz | username + password | 4th Dimension is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `aidoruonline` | private | English | https://aidoru-online.me | cookie | Aidoru!Online is a JAPANESE Private Torrent Tracker for Female Japanese Idol related files |
| `aither-api` | private | English | https://aither.cc | API key | Aither is a Private Torrent Tracker for HD MOVIES / TV |
| `AlphaRatio` | private | English | https://alpharatio.cc | username + password | AlphaRatio(AR) is a Private Torrent Tracker for 0DAY / GENERAL |
| `anthelion-api` | private | English | https://anthelion.me | API key | Anthelion (ANT) is a Private Torrent Tracker for MOVIES |
| `asiandvdclub` | private | English | https://asiandvdclub.org | cookie | AsianDVDClub (ADC) is a Private Torrent Tracker for ASIAN DVD and BluRay |
| `AvistaZ` | private | English | https://avistaz.to | username + password + pid | Aka AsiaTorrents |
| `backups` | private | English | https://back-ups.me | username + password | Back-Ups is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `BeyondHD` | private | English | https://beyond-hd.me | API key + RSS key | BeyondHD (BHD) is a Private Torrent Tracker for HD MOVIES / TV |
| `binarybay` | private | English | https://binarybay.cc | API key | BinaryBay is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `bitagent` | private | English | https://bit-agent.org | API key | BitAgent is a Private Torrent Tracker for MOVIES / TV |
| `bitgamer` | private | English | https://bitgamer.ch | username + password | bitGAMER is a Private Torrent Tracker for GAMES |
| `BitHDTV` | private | English | https://www.bit-hdtv.com | cookie | BIT-HDTV - Home of High Definition |
| `bitturk` | private | English | https://bitturk.net | username + password | BiTTuRK is a TURKISH Private Torrent Tracker for HD MOVIES / TV / GENERAL. This Indexer is for English only. |
| `blutopia-api` | private | English | https://blutopia.cc | API key | Blutopia (BLU) is a Private Torrent Tracker for HD MOVIES / TV |
| `bootytape` | semi-private | English | https://ssl.bootytape.com | username + password | BootyTape is a Semi-Private Torrent Tracker for 3X |
| `boxingtorrents` | private | English | https://tc-boxing.com | cookie | Boxing Torrents is a Private Torrent Tracker for BOXING |
| `BroadcasTheNet` | private | English | https://api.broadcasthe.net | API key | BroadcasTheNet (BTN) is an invite-only torrent tracker focused on TV shows |
| `bwtorrents` | private | English | https://bwtorrents.tv | username + password | BwTorrents is an INDIAN Private Torrent Tracker for MOVIES / TV |
| `cinemageddon` | private | English | https://cinemageddon.net | username + password | Cinemageddon is a Private Torrent Tracker for B-movies |
| `cinematik` | private | English | https://cinematik.net | API key | Cinematik is a Private tracker for full BD and DVD discs of non-mainstream movies, niche cinema and arthouse. |
| `CinemaZ` | private | English | https://cinemaz.to | username + password + pid | CinemaZ (EuTorrents) is a Private Torrent Tracker for FOREIGN NON-ASIAN MOVIES. |
| `concertos` | private | English | https://concertos.live | API key | Concertos is a Private Torrent Tracker for Live Concerts with Strict Quality Control |
| `danishbits-api` | private | English | https://danishbits.me | API key | DanishBits is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `darkpeers` | private | English | https://darkpeers.org | API key | Darkpeers is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `datascene-api` | private | English | https://datascene.xyz | API key | DataScene (DS) is a ROMANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `desitorrents-api` | private | English | https://torrent.desi | API key | DesiTorrents is an INDIAN Private Torrent Tracker for MOVIES / TV |
| `digitalcore-api` | private | English | https://digitalcore.club | API key | DigitalCore (DC) is a Private Torrent Tracker for 0DAY / GENERAL |
| `dirtybytes-api` | private | English | https://dirtybytes.net | API key + passkey | DirtyBytes is a Private Torrent Tracker for 3X |
| `docspedia` | private | English | https://www.docspedia.world | cookie | DocsPedia is a Private Torrent Tracker for E-LEARNING |
| `dreadvault-api` | private | English | https://dreadvault.org | API key | DreadVault is a Private Torrent Tracker for HORROR MOVIES / TV |
| `empornium` | private | English | https://emparadise.rs | username + password | Empornium (EMP) is a Private Torrent Tracker for 3X |
| `empornium2fa` | private | English | https://emparadise.rs | cookie | Empornium (EMP) is a Private Torrent Tracker for 3X. This indexer uses cookie login for 2FA. |
| `ExoticaZ` | private | English | https://exoticaz.to | username + password + pid | ExoticaZ (YourExotic) is a Private Torrent Tracker for 3X |
| `eztvl` | semi-private | English | https://eztvx.to | username + password | EZTV is a Public torrent site for TV shows. This indexer supports login. |
| `femdomcult` | private | English | https://femdomcult.org | username + password | Femdomcult is a Private Torrent Tracker for FETISH 3X |
| `fileiplay` | private | English | https://fileiplay.org | API key | FileIplay is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `FileList.io` | private | English | https://filelist.io | username + passkey | FileList (FL) is a ROMANIAN Private Torrent Tracker for 0DAY / GENERAL |
| `flood` | private | English | https://flood.st | API key | Flood (FLD) is a Private Torrent Tracker for MOVIES / TV |
| `funfile` | private | English | https://www.funfile.org | username + password | FunFile is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `gay-torrents` | semi-private | English | https://www.gay-torrents.net | username + password | Gay-Torrents.net is a Private Torrent Tracker for GAY 3X |
| `gaytorrentru` | private | English | https://www.gaytor.rent | cookie | GayTorrent.ru is a Private Torrent Tracker for GAY 3X |
| `GazelleGames` | private | English | https://gazellegames.net | API key | GazelleGames (GGn) is a Private Torrent Tracker for GAMES |
| `GreatPosterWall` | private | English | https://greatposterwall.com | username + password + cookie | GreatPosterWall (GPW) is a CHINESE Private site for MOVIES |
| `happyfappy` | private | English | https://www.happyfappy.net | username + password | HappyFappy (HF) is a Private Torrent Tracker for 3X |
| `happyfappy2fa` | private | English | https://www.happyfappy.net | cookie | HappyFappy (HF) is a Private Torrent Tracker for 3X. This indexer uses cookie login for 2FA. |
| `hawke-uno` | private | English | https://hawke.uno | API key | hawke-uno (HUNO) is a Private Torrent Tracker for HD MOVIES / TV |
| `HD-Torrents` | private | English | https://hdts.ru | username + password | HD-Torrents is a private torrent website with HD torrents and strict rules on their content. |
| `hd-unit3d-api` | private | English | https://hd-united.vn | API key | HD-UNiT3D is a Private Torrent Tracker for HD MOVIES / TV |
| `HDBits` | private | English | https://hdbits.org | username + API key | Best HD Tracker |
| `hdspace` | private | English | https://hd-space.org | username + password | HD-Space (HDS) is a Private Torrent Tracker for HD MOVIES / TV |
| `hdspacecookie` | private | English | https://hd-space.org | cookie | HD-Space (HDS) is a Private Torrent Tracker for HD MOVIES / TV. This uses the cookie method for access |
| `hhd-api` | private | English | https://homiehelpdesk.net | API key | HHD is a Private Torrent Tracker for MOVIES / TV / GAMES |
| `ImmortalSeed` | private | English | https://immortalseed.me | username + password | ImmortalSeed (iS) is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `IPTorrents` | private | English | https://iptorrents.com | cookie | IPTorrents (IPT) is a Private Torrent Tracker for 0DAY / GENERAL. |
| `krazyzone` | private | English | https://krazyzone.net | cookie | KrazyZone is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `lastdigitalunderground` | private | English | https://theldu.to | API key | Last Digital Underground (LDU) is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `learnflakes` | private | English | https://learnflakes.net | cookie | LearnFlakes is a Private Torrent Tracker for CERTIFICATE / TRAINING E-LEARNING |
| `leech24` | private | English | https://leech24.net | cookie | leech24 is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `lst` | private | English | https://lst.gg | API key | LST is an ENGLISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `luminarr-api` | private | English | https://luminarr.me | API key | Luminarr is a Private Torrent Tracker for MOVIES / TV |
| `midnightscene` | private | English | https://midnightscene.cc | API key | MidnightScene is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `milkie` | private | English | https://milkie.cc | API key | Milkie.cc (ME) is Private Torrent Tracker for 0DAY / GENERAL |
| `mma-torrents` | private | English | https://mma-torrents.com | cookie | MMA-Torrents is a Private Torrent Tracker for MMA (Mixed Martial Arts) |
| `mousebits` | private | English | https://mousebits.com | username + password | MouseBits is a Private Torrent Tracker for all things Disney |
| `mvgroupforum` | semi-private | English | https://forums.mvgroup.org | username + password | MVGroup is a Semi-Private Torrent Tracker dedicated to UK TV and DOCUMENTARIES. This definition is for the Fo… |
| `mvgroupmain` | semi-private | English | https://forums.mvgroup.org | username + password | MVGroup is a Semi-Private Torrent Tracker dedicated to UK TV and DOCUMENTARIES. This definition is for the Ma… |
| `myspleen` | private | English | https://www.myspleen.org | cookie | MySpleen is a Private Torrent Tracker for TV / COMEDY / ANIMATION / 80-90’S VHS NOSTALGIA |
| `Nebulance` | private | English | https://nebulance.io | API key | Nebulance (NBL) is a ratioless Private Torrent Tracker for TV |
| `nightbloom-api` | private | English | https://nightbloom.cx | API key | NightBloom is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `nordicbytes` | private | English | https://nordicbytes.org | API key | NordicBytes is a Mixed NORDIC Private Torrent Tracker for MOVIES / TV / GENERAL |
| `nordicquality` | private | English | https://nordicq.org | API key | NordicQuality is a NORDIC Private Torrent Tracker for MOVIES / TV / GENERAL |
| `oldtoonsworld` | private | English | https://oldtoons.world | API key | Old Toons World (OTW) is a Private Torrent Tracker for ANIMATED MOVIES / TV |
| `onlyencodes-api` | private | English | https://onlyencodes.cc | API key | OnlyEncodes+ is a Private Tracker for MOVIES / TV |
| `order66` | private | English | https://executeorder66.info | cookie | Order66 is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `PassThePopcorn` | private | English | https://passthepopcorn.me | API key | PassThePopcorn (PTP) is a Private site for MOVIES / TV |
| `peergarden` | private | English | https://peergarden.org | API key | PeerGarden (PG) is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `pixelcove` | private | English | https://www.pixelcove.me | username + password | PixelCove (Ultimate Gamer) is a Private Torrent Tracker for GAMES |
| `pixelcove2fa` | private | English | https://www.pixelcove.me | cookie | PixelCove2FA (Ultimate Gamer) is a Private Torrent Tracker for GAMES. Cookie Login for 2FA use. |
| `PiXELHD` | private | English | https://pixelhd.me | cookie | PixelHD (PxHD) is a ratioless Private Torrent Tracker for HD .MP4 MOVIES / TV |
| `podzemlje` | private | English | https://podzemlje.net | API key | Podzemlje is an EX-YU Private Torrent Tracker for MOVIES / TV / GENERAL |
| `pornorip` | private | English | https://www.pornorip.si | cookie | Pornorip is a Private Torrent Tracker for 3X DVD |
| `postman-api` | semi-private | English | http://tracker2.postman.i2p | API key | Postman is a Semi-Private I2P Torrent Tracker for MOVIES / TV / GENERAL. This indexer uses the API for login. |
| `PreToMe` | private | English | https://pretome.info | username + password + PIN | PreToMe is a ratioless 0Day/General tracker. |
| `ptfiles` | private | English | https://ptfiles.net | username + password | PTFiles (PTF) is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `pussytorrents` | semi-private | English | https://pussytorrents.org | username + password | PussyTorrents is a Semi-Private Torrent Tracker for 3X |
| `r3vwtf` | private | English | https://r3vuk.wtf | username + password | R3V WTF! is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `rastastugan-api` | private | English | https://rastastugan.org | API key | Rastastugan is a NORDIC Private Torrent Tracker for MOVIES / TV / GENERAL |
| `reelflix-api` | private | English | https://reelflix.cc | API key | ReelFLiX (HD4Free, LegacyHD) is a Private Torrent Tracker for HD MOVIES |
| `RetroFlix` | private | English | https://retroflix.club | email + password + API key | RetroFlix (RFX) is a Private Torrent Tracker for Classic Movies / TV / General Releases |
| `retromoviesclub-api` | private | English | https://retro-movies.club | API key | RetroMoviesClub (RMC) is a Private Torrent Tracker for Classic Movies |
| `retrotoon` | private | English | https://www.retrotoon.world | API key | RetroToon is a Private Torrent Tracker for ANIMATED MOVIES / TV |
| `RevolutionTT` | private | English | https://revott.me | username + password | The Revolution has begun |
| `SceneHD` | private | English | https://scenehd.org | passkey | SceneHD is Private site for HD TV / MOVIES |
| `scenetime-api` | private | English | https://www.scenetime.com | API key | SceneTime is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `Secret Cinema` | private | English | https://secret-cinema.pw | username + password | Secret Cinema is a Private ratioless site for rare MOVIES. |
| `seedpool-api` | private | English | https://seedpool.org | API key | seedpool is a Private Torrent Tracker for 0-DAY MOVIES / TV / GENERAL |
| `sextorrent-api` | private | English | https://sextorrent.myds.me | API key | SexTorrent is a Private Torrent Tracker for 3X / MOVIES / TV |
| `Shazbat` | private | English | https://www.shazbat.tube | username + password | Shazbat is a PRIVATE Torrent Tracker with highly curated TV content |
| `skipthecommercials-api` | private | English | https://skipthecommercials.xyz | API key | SkipTheCommercials (STC) is a Private Torrent Tracker for TV |
| `sktorrent-org` | semi-private | English | https://sktorrent.org | username + password | SkTorrent.org is a Semi-Private torrent site for MOVIES / TV/ GENERAL |
| `SpeedCD` | private | English | https://speed.cd | username + password | Your home now! |
| `stellarwinds` | private | English | https://stellarwinds.me | API key | Stellarwinds is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `swarmazon-api` | private | English | https://swarmazon.club | API key | Swarmazon is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `theempire` | private | English | https://theempire.click | cookie | TheEmpire (TE) is a Private Torrent Tracker for COMMONWEALTH TV / RADIO |
| `thegeeks` | private | English | https://thegeeks.click | cookie | The Geeks is a Private Torrent Tracker for Technology E-LEARNING |
| `thekitchen` | private | English | https://thekitchen.click | cookie | TheKitchen (TK) is a Private Torrent Tracker for COOKING / CUISINES / RECIPES |
| `theleachzone-api` | private | English | https://tlzdigital.com | API key | The Leach Zone (TLZ) is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `theoccult` | private | English | https://theoccult.click | cookie | TheOccult (TO) is a Private Torrent Tracker for CULT / MYTHOLOGY E-LEARNING |
| `theplace` | private | English | https://theplace.click | cookie | ThePlace (TP) is a Private Torrent Tracker for SEDUCTION / SELF-IMPROVEMENT E-LEARNING |
| `theshow` | private | English | https://theshow.click | cookie | TheShow (TSBZ) is a Private Torrent Tracker for ENTERTAINMENT-INDUSTRY E-LEARNING |
| `thevault` | private | English | https://thevault.click | cookie | TheVault (TVBZ) is a Private Torrent Tracker for BUSINESS / MARKETING E-LEARNING |
| `tmghub` | private | English | https://tmghub.org | API key | TmGHuB (TH) is an INDIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `Torrent Bytes` | private | English | https://www.torrentbytes.net | username + password | A decade of TorrentBytes |
| `torrentbd` | private | English | https://www.torrentbd.net | cookie | TorrentBD is a BANGLADESH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `torrentclaw` | private | English | https://torrentclaw.com | API key | TorrentClaw is a Private aggregate indexer of 10+ Public Torrent Trackers, with additional 'TrueSpec' metadat… |
| `TorrentDay` | private | English | https://tday.love | cookie | TorrentDay (TD) is a Private site for TV / MOVIES / GENERAL |
| `torrenting` | private | English | https://torrenting.com | cookie | Torrenting (TT) is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `torrentleech` | private | English | https://www.torrentleech.org | username + password | TorrentLeech (TL) is a Private Torrent Tracker for 0DAY / GENERAL. not here _ not scene |
| `uploadcx` | private | English | https://upload.cx | API key | upload.cx (ULCX) is a Private Torrent Tracker for MOVIES / TV |
| `upscalevault` | private | English | https://upscalevault.com | API key | Upscale Vault is a Private Torrent Tracker for AI upscaled and remastered MOVIES / TV |
| `vault-network` | private | English | https://vault-network.net | username + password | Vault network is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `XSpeeds` | private | English | https://www.xspeeds.eu | username + password | XSpeeds (XS) is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `xtremebytes` | private | English | https://xtremebytes.net | username + password | Xtreme Bytes (TorrentSurf) is a Private Torrent Tracker for MOVIES / TV / GENERAL |
| `yuscene-api` | private | English | https://yu-scene.net | API key | YUSCENE is a Private Tracker for MOVIES / TV |
| `zenith` | private | English | https://znth.cx | API key | Zenith is an Private Torrent Tracker for MOVIES / TV / GENERAL |

Other languages (317):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `arabp2p` | private | Arabic | https://www.arabp2p.net | username + password | ArabP2P is an ARABIC Private Torrent Tracker for MOVIES / TV / GENERAL |
| `arabscene` | private | Arabic | https://arabscene.me | username + password | ArabScene is an ARABIC Private Torrent Tracker for MOVIES / TV / GENERAL |
| `arabtorrents` | private | Arabic | https://arab-torrents.net | username + password | ArabTorrents is an ARABIC Private Torrent Tracker for MOVIES / TV / GENERAL |
| `13city` | private | Chinese | https://13city.org | cookie | 13City is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `13city-api` | private | Chinese | https://13city.org | API key + passkey | 13City is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `1ptbar` | private | Chinese | https://1ptba.com | cookie | 1ptbar is a CHINESE Private Torrent Tracker for MOVIES / TV / E-LEARNING |
| `1ptbar-api` | private | Chinese | https://1ptba.com | API key + passkey | 1ptbar is a CHINESE Private Torrent Tracker for MOVIES / TV / E-LEARNING |
| `52pt` | private | Chinese | https://52pt.site | username + password | 52PT is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `agsvpt` | private | Chinese | https://www.agsvpt.com | cookie | AGSVPT (Arctic Global Seed Vault) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `alingpt` | private | Chinese | https://pt.aling.de | cookie | alingPT is a CHINESE Private Torrent Tracker for MOVIES / TV |
| `alingpt-api` | private | Chinese | https://pt.aling.de | API key + passkey | alingPT is a CHINESE Private Torrent Tracker for MOVIES / TV |
| `audiences` | private | Chinese | https://audiences.me | cookie | Audiences is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `baozipt` | private | Chinese | https://p.t-baozi.cc | cookie | baoziPT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `baozipt-api` | private | Chinese | https://p.t-baozi.cc | API key + passkey | baoziPT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `btschool` | private | Chinese | https://pt.btschool.club | username + password | BTSCHOOL is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `byrbt` | private | Chinese | https://byr.pt | cookie | BYRBT is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `cangbaoge` | private | Chinese | https://cangbao.ge | cookie | cangbaoge (CBG) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `chdbits` | private | Chinese | https://ptchdbits.co | username + password | CHDBits is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `crabpt` | private | Chinese | https://crabpt.vip | username + password + 2FA code | CrabPT (蟹黄堡) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `crabpt-api` | private | Chinese | https://crabpt.vip | API key + passkey | CrabPT (蟹黄堡) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `cspt` | private | Chinese | https://cspt.top | cookie | Caishen (财神) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `cyanbug` | private | Chinese | https://cyanbug.net | username + password + 2FA code | cyanbug (大青虫) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `cyanbug-api` | private | Chinese | https://cyanbug.net | API key + passkey | cyanbug (大青虫) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `daxiangjiao` | private | Chinese | https://pt.daxiangjiao.org | cookie | DaXiangJiao (大香蕉) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `daxiangjiao-api` | private | Chinese | https://pt.daxiangjiao.org | API key + passkey | DaXiangJiao (大香蕉) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `depthstudio` | private | Chinese | https://dstudio.me | cookie | Depth Studio is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `depthstudio-api` | private | Chinese | https://dstudio.me | API key + passkey | Depth Studio is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `discfan` | private | Chinese | https://discfan.net | username + password | DiscFan is a CHINESE Private Torrent Tracker for MOVIES / TV |
| `discfan-api` | private | Chinese | https://discfan.net | API key + passkey | DiscFan is a CHINESE Private Torrent Tracker for MOVIES / TV |
| `dubhe` | private | Chinese | https://dubhe.site | cookie | dubhe (天枢) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `freefarm` | private | Chinese | https://pt.0ff.cc | cookie | Free Farm (自由农场) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `freefarm-api` | private | Chinese | https://pt.0ff.cc | API key + passkey | Free Farm (自由农场) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ggpt` | private | Chinese | https://www.gamegamept.com | cookie | GGPT is a CHINESE Private Torrent Tracker for GAMES |
| `haidan` | private | Chinese | https://www.haidan.cc | username + password | HaiDan is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `haitang` | private | Chinese | https://www.htpt.cc | username + password | Hǎitáng (海棠PT) is a CHINESE Private Torrent Tracker for OPERA / CROSSTALK |
| `hdarea` | private | Chinese | https://hdarea.club | cookie | HDArea (HDA) is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `hdbao` | private | Chinese | https://hdbao.cc | cookie | HDBao is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hdbao-api` | private | Chinese | https://hdbao.cc | API key + passkey | HDBao is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hdc` | private | Chinese | https://hdcity.city | username + password | HDCiTY (HDC) is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `hdchina` | private | Chinese | https://hdwing.org | cookie | HDChina (HDWing) is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `hdclone` | private | Chinese | https://pt.hdclone.top | username + password + 2FA code | HDClone is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hddolby` | private | Chinese | https://www.uhddolby.com | cookie | HD Dolby is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `hdfans` | private | Chinese | https://hdfans.org | username + password + 2FA code | HDFans is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hdhome` | private | Chinese | https://hdhome.org | cookie | HDHome is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `hdkylin` | private | Chinese | https://na.hdkylin.com | cookie | HDKylin (麒麟) is a CHINESE Private tracker for MOVIES / TV / GENERAL |
| `hdroute` | private | Chinese | http://hdroute.org | username + password | HDRoute is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `hdsky` | private | Chinese | https://hdsky.me | cookie | HDSky is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `hdtime` | private | Chinese | https://hdtime.org | cookie | HDtime is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `hdu` | private | Chinese | https://pt.upxin.net | username + password | HDU is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `hdvideo` | private | Chinese | https://hdvideo.top | username + password + 2FA code | HDVideo is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hdvideo-api` | private | Chinese | https://hdvideo.top | API key + passkey | HDVideo is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hhanclub` | private | Chinese | https://hhanclub.net | username + password + 2FA code | HHanClub is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `hudbt` | private | Chinese | https://hudbt.hust.edu.cn | username + password | HUDBT (蝴蝶) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `kamept` | private | Chinese | https://kamept.com | cookie | KamePT is a CHINESE Private Torrent Tracker for 3X |
| `keepfriends` | private | Chinese | https://pt.keepfrds.com | cookie | Keep Friends (FRDS-PT) is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `kelu` | private | Chinese | https://our.kelu.one | username + password + 2FA code | Kelu is a CHINESE Private Torrent Tracker for GAY 3X |
| `kufei` | private | Chinese | https://kufei.org | cookie | Kufei (库非) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `kufei-api` | private | Chinese | https://kufei.org | API key + passkey | Kufei (库非) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `lajidui` | private | Chinese | https://pt.lajidui.top | cookie | lajidui is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `lajidui-api` | private | Chinese | https://pt.lajidui.top | API key + passkey | lajidui is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `lemonhd-net` | private | Chinese | https://lemonhd.net | username + password | LemonHD.net is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `lemonhd-net-api` | private | Chinese | https://lemonhd.net | API key + passkey | LemonHD.net is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `longpt` | private | Chinese | https://longpt.org | username + password + 2FA code | LongPT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `longpt-api` | private | Chinese | https://longpt.org | API key + passkey | LongPT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `luckpt` | private | Chinese | https://pt.luckpt.de | cookie | LuckPT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `M-Team - TP` | private | Chinese | https://kp.m-team.cc | API key | M-Team TP (MTTP) is a CHINESE Private Torrent Tracker for HD MOVIES / TV / 3X |
| `march` | private | Chinese | https://duckboobee.org | cookie | March is a CHINESE Private Torrent Tracker for MOVIES / TV |
| `muxuege` | private | Chinese | https://pt.muxuege.org | cookie | Muxuege is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `nanyangpt` | private | Chinese | https://nanyangpt.com | cookie | NanyangPT (南洋) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `nicept` | private | Chinese | https://www.nicept.net | cookie | NicePT is a CHINESE Private Torrent Tracker for 3X |
| `nicept-api` | private | Chinese | https://www.nicept.net | API key + passkey | NicePT is a CHINESE Private Torrent Tracker for 3X |
| `njtupt` | private | Chinese | https://njtupt.top | username + password + 2FA code | njtupt (浦园) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `novahd` | private | Chinese | https://pt.novahd.top | cookie | NovaHD is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `oshenpt` | private | Chinese | https://www.oshen.win | username + password + 2FA code | OshenPT is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `oshenpt-api` | private | Chinese | https://www.oshen.win | API key + passkey | OshenPT is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `ourbits` | private | Chinese | https://ourbits.club | cookie | OurBits (HDPter) is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `panda` | private | Chinese | https://pandapt.net | cookie | Panda is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `phoenixpt` | private | Chinese | https://pt.521.best | cookie | PhoenixPT (凤凰PT) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `phoenixpt-api` | private | Chinese | https://pt.521.best | API key + passkey | PhoenixPT (凤凰PT) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `playletpt` | private | Chinese | https://playlet.cc | cookie | PlayletPT is a CHINESE Private Torrent Tracker for Short Drama |
| `ptcafe` | private | Chinese | https://ptcafe.club | username + password + 2FA code | PTCafe (咖啡) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ptcafe-api` | private | Chinese | https://ptcafe.club | API key + passkey | PTCafe (咖啡) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ptcc` | private | Chinese | https://cc.mypt.cc | cookie | PTCC (我的PT) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ptfans` | private | Chinese | https://ptfans.cc | cookie | PTFans is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ptgtk` | private | Chinese | https://pt.gtkpw.xyz | username + password + 2FA code | PT GTK is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ptgtk-api` | private | Chinese | https://pt.gtkpw.xyz | API key + passkey | PT GTK is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `pthome` | private | Chinese | https://www.pthome.net | cookie | PTHome is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `ptitzmx` | private | Chinese | https://pt.itzmx.com | username + password | PT分享站 (itzmx) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ptlgs` | private | Chinese | https://ptlgs.org | username + password + 2FA code | PTLGS is a CHINESE Private Torrent Tracker for MOVIES / TV |
| `ptsbao` | private | Chinese | https://ptsbao.club | cookie | PTSBAO (烧包) is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `ptsbao-api` | private | Chinese | https://ptsbao.club | API key + passkey | PTSBAO (烧包) is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `ptskit` | private | Chinese | https://www.ptskit.org | cookie | PTSKIT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ptskit-api` | private | Chinese | https://www.ptskit.org | API key + passkey | PTSKIT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `pttey` | private | Chinese | https://pt.tey.cc | cookie | PTTey is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `pttime` | private | Chinese | https://www.pttime.org | username + password | PTTime is a ratioless CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `ptzone` | private | Chinese | https://ptzone.xyz | cookie | PTzone is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ptzone-api` | private | Chinese | https://ptzone.xyz | API key + passkey | PTzone is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `putao` | private | Chinese | https://pt.sjtu.edu.cn | username + password | PuTao (葡萄) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `qingwa` | private | Chinese | https://www.qingwapt.com | cookie | Qingwa (青蛙) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `railgunpt` | private | Chinese | https://bilibili.download | username + password + 2FA code | RailgunPT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `railgunpt-api` | private | Chinese | https://bilibili.download | API key + passkey | RailgunPT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `rousi-pro` | private | Chinese | https://rousi.pro | cookie | Rousi.pro is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `sbpt` | private | Chinese | https://sbpt.link | username + password + 2FA code | SBPT is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `sewerpt` | private | Chinese | https://sewerpt.com | username + password + 2FA code | SewerPT (下水道) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `soulvoice` | private | Chinese | https://pt.soulvoice.club | username + password + 2FA code | SoulVoice (聆音Club) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `soulvoice-api` | private | Chinese | https://pt.soulvoice.club | API key + passkey | SoulVoice (聆音Club) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `springsunday` | private | Chinese | https://springsunday.net | cookie | SpringSunday (SSD) is a CHINESE Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `tangpt` | private | Chinese | https://www.tangpt.top | cookie | TangPT (躺平) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `tjupt` | private | Chinese | https://tjupt.org | cookie | TJUPT (北洋园PT) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `tlfbits` | private | Chinese | https://pt.eastgame.org | username + password | TLFBits is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `torrentccf` | private | Chinese | https://et8.org | cookie | TorrentCCF (TCCF) is a CHINESE Private Torrent Tracker for HD MOVIES / TV |
| `totheglory` | private | Chinese | https://totheglory.im | username + password | ToTheGlory (TTG) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `totheglory2fa` | private | Chinese | https://totheglory.im | cookie | ToTheGlory (TTG) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL. This indexer uses cookie log… |
| `ubits` | private | Chinese | https://ubits.club | cookie | UBits is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ultrahd` | private | Chinese | https://ultrahd.net | cookie | UltraHD is a CHINESE Private Torrent Tracker for UHD MOVIES / TV / GENERAL |
| `ultrahd-api` | private | Chinese | https://ultrahd.net | API key + passkey | UltraHD is a CHINESE Private Torrent Tracker for UHD MOVIES / TV / GENERAL |
| `wintersakura` | private | Chinese | https://wintersakura.net | username + password + 2FA code | WinterSakura is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `xdy` | private | Chinese | https://xdypt.vip | cookie | XDY (修道院) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `xdy-api` | private | Chinese | https://xdypt.vip | API key + passkey | XDY (修道院) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `xingwan` | private | Chinese | https://xingwan.cc | cookie | Xingwan (星湾) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `xingyung` | private | Chinese | https://pt.xingyungept.org | cookie | Xingyung (星陨阁) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `xloli` | private | Chinese | https://mua.xloli.cc | cookie | xloli (ilolicon PT) is a CHINESE Private Torrent Tracker for LOLICON / MOVIES / 3X |
| `xloli-api` | private | Chinese | https://mua.xloli.cc | API key + passkey | xloli (ilolicon PT) is a CHINESE Private Torrent Tracker for LOLICON / MOVIES / 3X |
| `zmpt` | private | Chinese | https://zmpt.cc | cookie | ZmPT (织梦) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `zmpt-api` | private | Chinese | https://zmpt.cc | API key + passkey | ZmPT (织梦) is a CHINESE Private Torrent Tracker for MOVIES / TV / GENERAL |
| `zrpt` | private | Chinese | https://naturept.top | cookie | ZRPT (自然) is a CHINESE Private Torrent Tracker for Documentaries |
| `drugari` | private | Croatian | http://drugari.org | username + password | Drugari is a CROATIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `torrenthr-api` | private | Croatian | https://www.torrenthr.org | API key | TorrentHR is a ratioless CROATIAN Private Torrent Tracker for 0DAY / GENERAL |
| `bluraytracker` | private | Czech | https://bluraytracker.cz | username + password | BlurayTracker is a CZECH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ceskeforum` | private | Czech | https://t.ceskeforum.com | username + password | CeskeForum is a CZECH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hd-club` | private | Czech | https://hd-czech.eu | username + password | HD-CLUB is a CZECH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `sktorrent` | semi-private | Czech | https://sktorrent.eu | username + password | Sk-CzTorrent is a CZECH/SLOVAK Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `trezzor` | private | Czech | https://tracker.czech-server.com | username + password | TreZzoR is a CZECH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `trezzorcookie` | private | Czech | https://tracker.czech-server.com | cookie | TreZzoR is a CZECH Private Torrent Tracker for MOVIES / TV / GENERAL. This uses the cookie method for access |
| `torrent-heaven` | private | Dutch | https://www.torrentheaven.org | username + password | Torrent Heaven is a DUTCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `finelite` | private | Finnish | https://finelite.org | username + password | FinElite (FE) is a FINNISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `abnormal-api` | private | French | https://abn.lol | API key | ABNormal (ABN) is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `astratorrent` | private | French | https://astratorrent.la | API key | AstraTorrent is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `c411` | private | French | https://c411.org | API key | C411 (Community 411) is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `crazyspirits-api` | private | French | https://crazyspirits.com | passkey | Crazy Spirits is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `draupnirr` | semi-private | French | https://draupnirr.xyz | API key | Draupnirr (Yggrasil) is a FRENCH Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `g3minitr4ck3r-api` | private | French | https://gemini-tracker.org | API key | G3MINI TR4CK3R is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `generationfree-api` | private | French | https://generation-free.org | API key | Generation-Free (GF-Free) is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hdforever-api` | private | French | https://hdf.world | API key | HD-Forever (HD-F) is a French private tracker dedicated to movies, TV shows, animation, documentaries, concer… |
| `hdonly-api` | private | French | https://hd-only.org | API key | HD-Only (HD-O) is a FRENCH Private Torrent Tracker for HD MOVIES / TV |
| `lesaloon` | private | French | https://lesaloonv2-0.lol | username + password | Le Saloon is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `nostradamus` | private | French | https://nostradamus.foo | API key | Nostradamus is a ratioless FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `teamflix` | private | French | https://tracker.teamflix.cc | API key | TeamFlix is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `theoldschool-api` | private | French | https://theoldschool.cc | API key | The Old School (TOS) is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `tr4ker` | semi-private | French | https://tr4ker.net | API key | TR4KER is a FRENCH Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `v3x` | private | French | https://v3x.club | API key | V3X is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `wihd` | private | French | https://world-in-hd.net | username + password | World-In-HD is a Private Torrent Tracker. Your world in HD |
| `yggreborn-api` | private | French | https://www.yggreborn.org | passkey | YggReborn is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `zxxclub` | private | French | https://zxxclub.com | API key | ZXX CLUB is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `angel-of-liberty` | private | German | https://angel-of-liberty.com | username + password + PIN | Angel-of-Liberty is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `Bittorrentfiles` | private | German | https://bittorrentfiles.me | - | Bittorrentfiles is a Private GERMAN Torrent Tracker for MOVIES / TV / GENERAL |
| `borgzelle` | private | German | https://borgzelle.borg | username + password | Borgzelle is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `dasunerwartete` | private | German | https://dasunerwartete.biz | username + password | Das Unerwartete (D-U) is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `dasunerwartete-api` | private | German | https://dasunerwartete.biz | API key | Das Unerwartete (D-U) is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL. This is the API version. |
| `deep-water-api` | private | German | https://deep-water.info | API key | Deep-Water is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ds-reloaded` | private | German | https://ds-reloaded.com | cookie | DS-Reloaded (DS.R) is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `explosiv-world` | private | German | https://explosiv-world.biz | username + password | Explosiv-World (E-W) is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `goldengate` | private | German | https://leo-test.store | username + password | Golden Gate (GG) is a Private GERMAN tracker for MOVIES / TV / GENERAL |
| `houseofdevil` | private | German | https://h-o-d.org | username + password + PIN | House of Devil is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `immortuos` | private | German | https://immortuos.life | username + password | Immortuos is a GERMAN Private Tracker for MOVIES / TV |
| `jme-reunit3d-api` | private | German | https://jme-reunit3d.de | API key | JME-REUNIT3D is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `madsrevolution` | private | German | https://madsrevolution.net | username + password | MaDs Revolution is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `mnv` | private | German | https://mnvv2.info | username + password | MNV (Max-New-Vision) is a Private GERMAN Torrent Tracker for MOVIES / TV / GENERAL |
| `rockethd` | private | German | https://rocket-hd.cc | API key | RocketHD is a GERMAN Private Torrent Tracker for MOVIES / TV |
| `speedmasterhd` | private | German | https://speedmaster-hd.net | username + password | Speedmaster HD is a GERMAN Time based Torrent Tracker for MOVIES / TV |
| `spiritofrevolution` | private | German | https://sor-next.org | username + password | Spirit of Revolution is a GERMAN Time based Torrent Tracker for 0DAY |
| `thecrazyones` | private | German | https://thecrazyones.hopto.org | username + password + PIN | The Crazy Ones is a Private GERMAN Torrent Tracker for MOVIES / TV / GENERAL |
| `thefallingangels` | private | German | https://tfa.tf | username + password + PIN | The Falling Angels (TFA) is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `thenewfun` | private | German | https://the-new-fun.com | username + password | The-New-Fun is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `TorrentSyndikat` | private | German | https://torrent-syndikat.org | API key | A German general tracker |
| `torrenttrader` | private | German | https://the-torrent-trader.com | username + password + PIN | Torrent Trader is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `trackerformers` | private | German | https://trackerformers.org | username + password + PIN | Trackerformers is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `unbreakable` | private | German | https://unbreakable5.eu | username + password + PIN | Unbreakable is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `world-of-tomorrow-api` | private | German | https://w-o-t.pro | API key | World-of-Tomorrow is a GERMAN Private tracker for MOVIES / TV / GENERAL |
| `hellashut` | private | Greek | https://hellashut.net | username + password | HellasHut is a GREEK Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hellashut-api` | private | Greek | https://hellashut.net | passkey | HellasHut is a GREEK Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hellenic-hd-api` | private | Greek | https://hellenic-hd.cc | API key | HELLENIC-HD is a GREEK Private Torrent Tracker for MOVIES / TV / GENERAL |
| `magico` | private | Greek | https://mpellas.me | username + password | Magico (Trellas) is a GREEK Private Torrent Tracker for MOVIES / TV / GENERAL |
| `oldgreektracker` | private | Greek | https://greekseeders.site | username + password | Old Greek Tracker (OGT) is a GREEK Private Torrent Tracker for PRE-2020 MOVIES / TV / GENERAL |
| `peeratiko` | private | Greek | https://peeratiko.org | username + password | Peeratiko is a GREEK Private Torrent Tracker for MOVIES / TV / GENERAL |
| `fuzer` | private | Hebrew | https://www.fuzer.xyz | cookie | Fuzer (FZ) is an ISRAELI Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hebits` | private | Hebrew | https://hebits.net | cookie | Hebits (HB) is an ISRAELI Private Torrent Tracker for MOVIES / TV / GENERAL. |
| `aftershock` | private | Hungarian | https://aftershock.hu | cookie | Aftershock is a HUNGARIAN Private Torrent Tracker for MOVIES / GENERAL |
| `beload` | private | Hungarian | https://beload.pro | cookie | Beload is a HUNGARIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `bestcore` | private | Hungarian | https://best-core.info | cookie | Best-Core is a HUNGARIAN Private Tracker for MOVIES / TV / GENERAL |
| `bigcore` | private | Hungarian | https://bigcore.eu | cookie | BigCore is a HUNGARIAN Private Tracker for MOVIES / TV / GENERAL |
| `bitbazis` | private | Hungarian | https://bitbazis.net | cookie | Bit-Bázis is a HUNGARIAN Private Tracker for MOVIES / TV |
| `bithumen` | private | Hungarian | https://bithumen.be | cookie | BitHUmen is a HUNGARIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `bitporn` | private | Hungarian | https://bitporn.eu | API key | BitPorn (Malacka) is a HUNGARIAN Private Torrent Tracker for 3X |
| `carpathians` | private | Hungarian | https://mycarpathians.net | username + password | Carpathians is a HUNGARIAN Private Torrent Tracker for 0DAY / GENERAL |
| `diablotorrent` | private | Hungarian | https://diablotorrent.net | username + password | Diablo Torrent is a HUNGARIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `estone` | private | Hungarian | https://estone.cc | username + password | eStone (BigTorrent) is a HUNGARIAN Private Torrent Tracker for 0DAY / GENERAL |
| `fenyarnyek-tracker` | semi-private | Hungarian | http://tracker.fenyarnyek.com | username + password | Fenyarnyek-Tracker is a HUNGARIAN Semi-Private site for TV / MOVIES / GENERAL |
| `gigatorrents` | private | Hungarian | https://gigatorrents.ws | username + password | GigaTorrents is a HUNGARIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `herobit` | private | Hungarian | https://herobit.info | cookie | HeroBit is a HUNGARIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `huntorrent` | semi-private | Hungarian | https://huntorrent.org | cookie | HunTorrent is a HUNGARIAN Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `insanetracker` | private | Hungarian | https://newinsane.info | username + password | Insane Tracker is a HUNGARIAN Private Torrent Tracker for 0DAY / GENERAL |
| `kufirc` | private | Hungarian | https://kufirc.com | username + password | Kufirc is a HUNGARIAN Private tracker for 3X |
| `kufirc2fa` | private | Hungarian | https://kufirc.com | cookie | Kufirc is a HUNGARIAN Private tracker for 3X. This indexer uses cookie login for 2FA. |
| `majomparade` | private | Hungarian | https://majomparade.eu | cookie | Majomparádé (TurkDepo) is a HUNGARIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `matrix` | private | Hungarian | https://matrixworld.info | cookie | M.A.T.R.I.X is a HUNGARIAN Private Tracker for MOVIES / TV / GENERAL |
| `mesevilag` | private | Hungarian | https://mese-vilag.net | username + password | MeseVilág (Fairytale World) is a HUNGARIAN Private Torrent Tracker for ANIMATED MOVIES / TV |
| `ncore` | private | Hungarian | https://ncore.pro | username + password + 2FA code | nCore is a HUNGARIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `party-tracker` | private | Hungarian | https://party-tracker.info | username + password | Party-Tracker is a HUNGARIAN private tracker for MOVIES / TV / GENERAL |
| `punkshorror` | private | Hungarian | https://punck-tracker.net | cookie | Punk's Horror Tracker is a HUNGARIAN Private Tracker for Horror MOVIES / TV |
| `redangel` | private | Hungarian | https://red-angel.net | username + password | Red Angel is a HUNGARIAN Private Tracker for MOVIES / TV / GENERAL |
| `torrentmasters` | semi-private | Hungarian | https://torrentmasters.org | cookie | TorrentMasters is a HUNGARIAN semi-private tracker for MOVIES / TV / GENERAL |
| `whiteangel` | private | Hungarian | https://white-angel.hu | username + password | White Angel is a HUNGARIAN Private Tracker for MOVIES / TV |
| `ztracker` | semi-private | Hungarian | https://ztracker.cc | username + password | Ztracker is a HUNGARIAN Semi-Private Torrent Tracker for 0DAY / GENERAL |
| `arabafenice` | private | Italian | https://www.arabafenice.me | username + password | Araba Fenice (Phoenix) is an ITALIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `futuretorrent` | private | Italian | https://futuretorrent.org | username + password | FutureTorrent is an ITALIAN Private PAY2DL Torrent Tracker for MOVIES / TV / GENERAL |
| `girotorrent` | private | Italian | https://girotorrent.org | username + password | Girotorrent is an ITALIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hdtorrentsit` | private | Italian | https://hdtorrents.eu | API key | HDTorrents.it is an ITALIAN Private PAY2DL site for MOVIES / TV |
| `ilcorsaroblu` | semi-private | Italian | https://ilcorsaroblu.org | username + password | il CorSaRo Blu is an ITALIAN Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `itatorrents` | private | Italian | https://itatorrents.xyz | API key | ItaTorrents is an ITALIAN Private tracker for MOVIES / TV / GENERAL |
| `shareisland-api` | private | Italian | https://shareisland.org | API key | Shareisland is a ITALIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `fanoin` | private | Latvian | https://www.fano.in | username + password | Fano.in is a LATVIAN Private Torrent Tracker for 0DAY / GENERAL |
| `linkomanija` | private | Lithuanian | https://www.linkomanija.net | username + password | LinkoManija is an LITHUANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `torrentlt` | private | Lithuanian | https://torrent.ai | username + password | Torrent.LT is a LITHUANIAN Private Torrent Tracker for 0DAY / GENERAL |
| `NorBits` | private | Norwegian | https://norbits.net | username + password + 2FA code | NorBits is a Norwegian Private site for MOVIES / TV / GENERAL |
| `best-torrents` | semi-private | Polish | https://best-torrents.com | username + password | Best-Torrents is a POLISH Semi-Private PAY2DL Torrent Tracker for MOVIES / TV / GENERAL |
| `cinemamovies` | private | Polish | https://cinemamovies.pl | cookie | CinemaMovieS_ZT is a POLISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `devil-torrents` | semi-private | Polish | https://devil-torrents.pl | username + password | Devil-Torrents is a POLISH Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `electro-torrent` | semi-private | Polish | https://electro-torrent.pl | cookie | Electro-Torrent is a POLISH Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ex-torrenty` | semi-private | Polish | https://ex-torrenty.org | cookie | Ex-torrenty is a POLISH Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `exitorrent-org` | private | Polish | https://exitorrent.org | cookie | exitorrent.org is a POLISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `helltorrents` | semi-private | Polish | https://helltorrents.com | username + password | HellTorrents is a POLISH Semi-Private PAY2DL Torrent Tracker for MOVIES / TV / GENERAL |
| `polishtorrent` | private | Polish | https://polishtorrent.top | API key | Polish Torrent (PTT) is a POLISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `polishtracker-api` | private | Polish | https://pte.nu | API key | PolishTracker is a POLISH Private Torrent Tracker for 0DAY / MOVIES / GENERAL |
| `redstartorrent` | private | Polish | http://rstorrent.org.pl | username + password | Red Star Torrent (RST) is a POLISH Private Torrent Tracker for MOVIES / TV |
| `btnext` | private | Portuguese | https://tracker.btnext.com | username + password | BTNext (BTNT) is a PORTUGUESE Private Torrent Tracker for 0DAY / GENERAL |
| `portugas-api` | private | Portuguese | https://portugas.org | API key | Portugas is a PORTUGUESE Private Torrent Tracker for 0DAY / GENERAL |
| `scenerush` | private | Portuguese | https://www.scene-rush.pt | username + password | SceneRush is a PORTUGUESE Private Torrent Tracker for 0DAY / GENERAL |
| `amigosshare` | private | Portuguese (BR) | https://amigos-share.club | API key | Amigos Share Club (ASC) is a BRAZILIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `bjshare` | private | Portuguese (BR) | https://bj-share.info | cookie | BJ-Share is a BRAZILIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `brasiltracker` | private | Portuguese (BR) | https://brasiltracker.org | cookie | BrasilTracker is a BRAZILIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `capybarabr` | private | Portuguese (BR) | https://capybarabr.com | API key | CapybaraBR is a BRAZILIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `samaritano` | private | Portuguese (BR) | https://samaritano.cc | API key | SAMARITANO is a BRAZILIAN Private tracker for MOVIES / TV / GENERAL |
| `czteam-api` | private | Romanian | https://czteam.me | passkey | CZTeam (CZT) is a ROMANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `funzone-api` | private | Romanian | https://myfunzone.org | API key | funZone is a ROMANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `lastfiles` | private | Romanian | https://lastfiles.ro | username + password | LastFiles (LF) is a ROMANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `seedcore-api` | private | Romanian | https://seedcore.net | API key | SeedCore (SC) is a ROMANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `seedfile` | private | Romanian | https://seedfile.io | username + password | SeedFile (SF) is a ROMANIAN Private Torrent Tracker for 0DAY / GENERAL |
| `shadow-api` | private | Romanian | https://shadow.vip3ra.org | API key | Shadow is a ROMANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `shadowbit` | private | Romanian | https://shadowbit.cc | API key | Shadowbit is a ratioless ROMANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `SpeedApp.io` | private | Romanian | https://speedapp.io | email + password + API key | SpeedApp is a ROMANIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `bluebird` | private | Russian | https://bluebird-hd.org | cookie | BlueBird is a RUSSIAN Private Torrent Tracker for HD MOVIES |
| `dxp` | semi-private | Russian | https://dxp.ru | username + password | Deaf Experts (DXP) is a RUSSIAN Semi-Private Torrent Tracker for MOVIES / TV with Russian Subtitles |
| `exkinoray` | semi-private | Russian | https://exkinoray.ru | username + password | ExKinoRay is a RUSSIAN Semi-Private Torrent Tracker for MOVIES / TV |
| `file-tracker` | semi-private | Russian | https://file-tracker.net | username + password | File Tracker is a RUSSIAN Semi-Private Torrent Tracker for MOVIES / GENERAL |
| `hdgalaktik` | semi-private | Russian | https://www.trackerpmr.com | cookie | HDGalaKtik is a RUSSIAN Semi-Private tracker for MOVIES / TV / GENERAL |
| `kinorun` | semi-private | Russian | http://kinorun.top | username + password | Kinorun is a RUSSIAN Semi-Private Torrent Tracker for 3X |
| `korsar` | private | Russian | http://filbi1976.org | cookie | Korsar is a RUSSIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `marinetracker` | semi-private | Russian | https://seatracker.org | username + password | Marine Tracker is a RUSSIAN Semi-Private Torrent Tracker for MARITIME E-LEARNING |
| `new-team` | semi-private | Russian | https://new-team.org | username + password | New-Team is a RUSSIAN Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `newstudiol` | semi-private | Russian | https://newstudio.tv | username + password | NewStudio is a RUSSIAN Public site for TV. This supports login. |
| `nirvana` | private | Russian | https://nirvana.li | API key | Nirvana is a Private RUSSIAN Tracker for MOVIES / TV |
| `noname-clubl` | semi-private | Russian | https://nnmclub.to | cookie | This is the NoNaMe Club indexer with Login enabled in the config. |
| `peersfm` | private | Russian | https://peers.fm | username + password | Peers.FM is a RUSSIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `pornolab` | semi-private | Russian | https://pornolab.net | username + password | PornoLab is a Semi-Private Russian site for 3X |
| `proporno` | semi-private | Russian | https://proporno.org | username + password | ProPorno is a RUSSIAN Semi-Private tracker for 3X |
| `rainbowtracker` | semi-private | Russian | https://gaytracker.ru | username + password | Rainbow Tracker is a RUSSIAN Semi-Private Torrent Tracker for LGBTQ MOVIES / TV |
| `rintor` | semi-private | Russian | https://rintor.org | username + password | RinTor is a Semi-Private Tracker for 3X |
| `riperam` | semi-private | Russian | https://riperam.org | username + password | RiperAM is a RUSSIAN Semi-Private Torrent Tracker for MOVIES / TV |
| `rudub` | semi-private | Russian | https://r4.rudub.world | username + password | RUDUB (ex-BaibaKoTV) is a RUSSIAN Semi-Private Torrent Tracker for TV |
| `rustorka` | semi-private | Russian | https://rustorka.com | cookie | Rustorka is a RUSSIAN Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `RuTracker.org` | semi-private | Russian | https://rutracker.org | username + password | RuTracker.org is a RUSSIAN Semi-Private site with a thriving file-sharing community |
| `selezen` | semi-private | Russian | https://use.selezen.club | username + password | seleZen is a RUSSIAN Semi-Private Torrent Tracker for MOVIES |
| `tapochek` | private | Russian | https://tapochek.net | username + password | Tapochek is a RUSSIAN Private Torrent Tracker for 0DAY / GENERAL |
| `teamhd` | private | Russian | https://teamhd.org | cookie | TeamHD is a RUSSIAN Private Torrent Tracker for HD MOVIES / TV |
| `traht` | semi-private | Russian | https://traht.org | username + password | TrahT is a RUSSIAN Semi-Private Torrent Tracker for 3X |
| `uztracker` | semi-private | Russian | https://uztracker.me | username + password | UzTracker is an UZBEK Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `crnaberza` | private | Serbian | https://www.crnaberza.com | username + password | CrnaBerza is a BALKAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `crnaberza2fa` | private | Serbian | https://www.crnaberza.com | cookie | CrnaBerza is a BALKAN Private Torrent Tracker for MOVIES / TV / GENERAL. This indexer uses cookie login for 2… |
| `infire` | private | Slovenian | https://infire.si | username + password | Infire is a SLOVENIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `mojblink` | private | Slovenian | https://www.mojblink.si | username + password | MOJBLiNK is a SLOVENIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `tornado` | private | Slovenian | https://www.tornado.si | username + password | Tornado is a SLOVENIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `emuwarez` | private | Spanish | https://emu-warez.com | API key | eMuwarez is a SPANISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `hdolimpo-api` | private | Spanish | https://hd-olimpo.club | API key | HD-Olimpo is a SPANISH Private Torrent Tracker for HD MOVIES / TV |
| `hdzero` | private | Spanish | https://hdzero.org | API key | HD Zero is a SPANISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `milnueve-api` | private | Spanish | https://tracker.milnueve.cc | API key | Milnueve is a SPANISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `nobs` | private | Spanish | https://nobs.rawsmoke.net | API key | NOBS (NUCLEAR ORDER BIT SYNDICATE) is a SPANISH Private Torrent Tracker for MOVIES / TV |
| `parabellumhd-api` | private | Spanish | https://parabellumhd.cx | API key | ParabellumHD is a SPANISH Private Torrent Tracker for HEVC & AV1-encoded MOVIES / TV |
| `puntotorrent` | private | Spanish | https://xbt.puntotorrent.com | username + password | PuntoTorrent is a SPANISH Private Torrent Tracker for 0DAY / GENERAL |
| `lat-team-api` | private | Spanish (MX) | https://lat-team.com | API key | Lat-Team is a SPANISH Private Torrent Tracker for MOVIES / TV |
| `superbits` | private | Swedish | https://superbits.org | cookie | SuperBits (SBS) is a SWEDISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `ultrabits-api` | private | Swedish | https://ultrabits.org | API key | Ultrabits is a NORDIC Private Torrent Tracker for MOVIES / TV / GENERAL |
| `bitded` | private | Thai | https://www.dedbit.com | username + password | Bitded is a THAI Private Torrent Tracker for MOVIES / TV / GENERAL |
| `siambit` | private | Thai | https://bearbit.org | username + password | SiamBIT is a THAI PAY2DL Private Torrent Tracker for GENERAL |
| `torrentdd` | private | Thai | https://www.torrentdd.com | cookie | TorrentDD (TodayBit) is a THAI Private Torrent Tracker for MOVIES / TV / GENERAL |
| `unlimitz` | private | Thai | https://www.unlimitz.biz | username + password | Unlimitz is a THAI Private Torrent Tracker for GENERAL |
| `hdturk` | private | Turkish | https://hdturk.club | cookie | HDTurk is a TURKISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `letseed` | private | Turkish | https://letseed.org | username + password | LetSeed is a TURKISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `torrent-turk` | private | Turkish | https://torrent-turk.de | cookie | TOrrent-tuRK (TORK) is a TURKISH Private Torrent Tracker for HD MOVIES / TV / GENERAL |
| `turkseed-api` | private | Turkish | https://turkseed.com | API key | TurkSeed (Aturk) is a TURKISH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `turktorrent` | private | Turkish | https://turktorrent.us | cookie | TurkTorrent (TT) is a TURKISH Private PAY2DL Torrent Tracker for MOVIES / TV / GENERAL |
| `0daykiev` | private | Ukrainian | https://tracker.0day.community | username + password | 0day.kiev.ua is a UKRAINIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `mazepa` | semi-private | Ukrainian | https://mazepa.to | username + password | Mazepa is an UKRAINIAN Semi-Private Torrent Tracker for Videos with Ukrainian soundtracks |
| `Toloka.to` | semi-private | Ukrainian | https://toloka.to | username + password | Toloka.to is a Semi-Private Ukrainian torrent site with a thriving file-sharing community |
| `uatorrent` | semi-private | Ukrainian | https://uator.to | username + password | UATorrent is a UKRAINIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `utopia` | private | Ukrainian | https://utp.to | API key | UTOPIA is a UKRAINIAN Private Tracker for HD MOVIES and TV |
| `nethd` | semi-private | Vietnamese | https://nethd.org | username + password | NetHD (VietTorrent) is a VIETNAMESE Semi-Private Torrent Tracker for HD MOVIES / TV |
| `vietmediaf` | private | Vietnamese | https://tracker.vietmediaf.store | API key | VietMediaF is a VIETNAMESE Private Torrent Tracker for MOVIES / TV |
| `arabicsource-api` | private | ar-SA | https://arabicsource.net | API key | ArabicSource is an ARABIC Private Torrent Tracker for MOVIES / TV |
| `aussierules` | private | en-AU | https://aussierul.es | username + password | AussieRul.es is a Private Torrent Tracker for AUSTRALIAN RULES FOOTBALL |
| `tasmanit` | private | en-AU | https://tasmanit.es | username + password | Tasmanit.es is a AUSTRALIAN / NEW ZEALAND Private Torrent Tracker for AUS/NZ TV |
| `cathoderaytube` | private | en-GB | https://www.cathode-ray.tube | username + password | Cathode-Ray.Tube (CRT) is a Private Torrent Tracker for CLASSIC MOVIES / TV |
| `crt2fa` | private | en-GB | https://www.cathode-ray.tube | cookie | Cathode-Ray.Tube (CRT) is a Private Torrent Tracker for CLASSIC MOVIES / TV. This indexer uses cookie login f… |
| `tribalmixes` | semi-private | en-GB | https://www.tribalmixes.com | username + password | TribalMixes is a Semi-Private Torrent Tracker for DJ MIXES |
| `btarg` | private | es-AR | https://www.btarg.com.ar | username + password | BTArg is an ARGENTINIAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `deildu` | semi-private | is-IS | https://deildu.net | username + password | Deildu is an ICELANDIC Semi-Private Torrent Tracker for MOVIES / TV / GENERAL |
| `trackermk` | private | mk-MK | https://trackermk.com | username + password | TrackerMK is a MACEDONIAN Private Torrent Tracker for MOVIES / TV / GENERAL |

### Anime / manga (19)

English-language (6):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `AnimeBytes` | private | English | https://animebytes.tv | username + passkey | AnimeBytes (AB) is the largest private torrent tracker that specialises in anime and anime-related content. |
| `AnimeZ` | private | English | https://animez.to | username + password + pid | AnimeZ (ex-AnimeTorrents) is a Private Torrent Tracker for ANIME / MANGA |
| `BakaBT` | private | English | https://bakabt.me | username + password | Anime Community |
| `infinityhd-api` | private | English | https://infinityhd.net | API key | InfinityHD is a Private Torrent Tracker for MOVIES / TV / ANIME / MUSIC |
| `nekobt` | public, API key | English | https://nekobt.to | API key | nekoBT is a Public Torrent Tracker for ANIME |
| `PrivateHD` | private | English | https://privatehd.to | username + password + pid | PrivateHD (PHD) is a Private Torrent Tracker for HD MOVIES / TV and the sister-site of AvistaZ, CinemaZ, Exot… |

Other languages (13):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `monikadesign-api` | private | Chinese | https://monikadesign.uk | API key | MonikaDesign is a CHINESE Private Torrent Tracker for MOVIES / TV / ANIME |
| `pterclub` | private | Chinese | https://pterclub.net | cookie | PTerClub (PT之友俱乐部) is a CHINESE Private Torrent Tracker for HD MUSIC VIDEOS / MOVIES / TV / ANIME |
| `snowpt` | private | Chinese | https://skyeysnow.com | username + password | SnowPT (SSPT) is a CHINESE Private Torrent Tracker for ANIME |
| `u2` | private | Chinese | https://u2.dmhy.org | cookie | U2 (U2分享園@動漫花園) is a CHINESE Private Torrent Tracker for ANIME |
| `locadora` | private | Portuguese (BR) | https://locadora.cc | API key | Locadora is a BRAZILIAN Private Torrent Tracker for MOVIES / TV / ANIME |
| `mdan` | private | Portuguese (BR) | https://bt.mdan.org | username + password | Mansão dos Animes (MDAN) is a BRAZILIAN Private Torrent Tracker for ANIME |
| `shakaw` | private | Portuguese (BR) | https://tracker.shakaw.com.br | username + password | ShaKaw is a BRAZILIAN Private Torrent Tracker for ANIME |
| `UniOtaku` | semi-private | Portuguese (BR) | https://tracker.uniotaku.com | username + password | UniOtaku is a BRAZILIAN Semi-Private Torrent Tracker for ANIME |
| `animetorrentsro` | private | Romanian | https://animetorrents.io | username + password | AnimeTorrents.ro (Anime Torrents Romania) is a ROMANIAN Private Torrent Tracker for ANIME / MANGA |
| `Anidub` | semi-private | Russian | https://tr.anidub.com | username + password | Anidub is RUSSIAN anime voiceover group and eponymous anime tracker. |
| `animebybelka` | semi-private | Russian | https://anibelka.com | cookie | Anime by Belka (Аниме от Белки) is a RUSSIAN Semi-Private Torrent Tracker for ANIME |
| `animelayer` | semi-private | Russian | https://animelayer.ru | username + password | AnimeLayer is a RUSSIAN Semi-Private Torrent Tracker for ANIME |
| `unionfansub` | semi-private | Spanish | https://torrent.unionfansub.com | username + password | Union Fansub is a SPANISH Semi-Private torrent site focused on ANIME |

### Music (43)

English-language (23):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `asiancinema` | private | English | https://eiga.moi | API key | AsianCinema is a Private Tracker for ASIAN MOVIES / TV / MUSIC |
| `audionews` | private | English | https://audionews.org | username + password | AudioNews (AN) is a Private Torrent Tracker for AUDIO SOFTWARE / SAMPLES / ETC |
| `bluetorrents` | private | English | https://bluetorrents.com | API key | BlueTorrents is a Private Torrent Tracker for MOVIES / TV / MUSIC / GENERAL |
| `DesiGaane` | private | English | https://desigaane.rocks | username + password | DesiGaane is a Private Torrent Tracker for DESI MUSIC |
| `dreamingtree` | semi-private | English | https://dreamingtree.org | username + password | DreamingTree is a Semi-Private Torrent Tracker for DAVE MATHEWS MUSIC / BOOTLEGS |
| `hdtorrents` | private | English | https://hdts.ru | username + password | HD-Torrents (HDT) is a Private Torrent Tracker for HD MOVIES / TV / MUSIC / 3X |
| `jpopsuki` | private | English | https://jpopsuki.eu | username + password | JPopSuki is a Private Torrent Tracker for ASIAN MUSIC |
| `jptv4us-api` | private | English | https://jptv4.us | API key | JPTV4us is a JAPANESE Private Torrent Tracker for MOVIES / TV / MUSIC / GENERAL |
| `karagarga` | private | English | https://karagarga.in | username + password | Karagarga is a Private Torrent Tracker that tracks non-hollywood, rare and obscure MOVIES, MUSIC and LITERATU… |
| `Libble` | private | English | https://libble.me | username + password + 2FA code | Libble is a Private Torrent Tracker for MUSIC |
| `lp-bits` | private | English | https://lp-bits.com | cookie | LP-Bits 2.0 is a Private Torrent Tracker for Linkin Park Music Releases." |
| `malayabits-api` | private | English | https://malayabits.cc | API key | Malayabits is a MALAYSIAN Private Torrent Tracker for MOVIES / TV / MUSIC |
| `metalguru` | private | English | https://metalguru.me | username + password | MetalGuru is a Private Torrent Tracker for GENERAL with focus on MUSIC |
| `metaltracker` | semi-private | English | https://en.metal-tracker.com | username + password | Metal Tracker is a Semi-Private Torrent Tracker dedicated to HEAVY METAL MUSIC. This definition is for the En… |
| `musebootlegs` | semi-private | English | https://musebootlegs.com | username + password | MuseBootlegs (MB) is a Semi-Private Torrent Tracker for MUSE MUSIC / BOOTLEGS |
| `Orpheus` | private | English | https://orpheus.network | API key | Orpheus (APOLLO) is a Private Torrent Tracker for MUSIC |
| `proaudiotorrents` | private | English | https://proaudiotorrents.org | cookie | ProAudioTorrents (PAT) is a Private Torrent Tracker for AUDIO SOFTWARE / SAMPLES / TUTORIALS / ETC |
| `Redacted` | private | English | https://redacted.sh | API key | REDActed (Aka.PassTheHeadPhones) is one of the most well-known music trackers. |
| `romanianmetaltorrents` | private | English | https://metal.iplay.ro | username + password | Romanian Metal Torrents (RMT) is a Private Torrent Tracker dedicated to METAL MUSIC. This definition is for t… |
| `themixingbowl` | semi-private | English | https://tmb.dj | username + password | themixingbowl (TMB) is a Semi-Private Torrent Tracker for DJ Music mixes |
| `thorhub-api` | private | English | https://thorhub.eu | API key | Thor HUB is a Private Torrent Tracker for MOVIES / TV / MUSIC |
| `trancetraffic` | private | English | https://www.trancetraffic.com | username + password | TranceTraffic is a Private Torrent Tracker for MUSIC |
| `zappateers` | private | English | https://zappateers.com | username + password | Zappateers is a Private Torrent Tracker for Frank Zappa MUSIC |

Other languages (20):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `carpt` | private | Chinese | https://carpt.net | username + password + 2FA code | CarPT is a CHINESE Private Torrent Tracker for HD MOVIES / TV / MUSIC |
| `DICMusic` | private | Chinese | https://dicmusic.com | username + password + cookie | DICMusic is a CHINESE Private Torrent Tracker for MUSIC |
| `musopia` | private | Chinese | https://www.musopia.vip | cookie | Musopia (音乐乌托邦) is a CHINESE Private Torrent Tracker for MUSIC |
| `musopia-api` | private | Chinese | https://www.musopia.vip | API key + passkey | Musopia (音乐乌托邦) is a CHINESE Private Torrent Tracker for MUSIC |
| `okpt` | private | Chinese | https://www.okpt.net | cookie | OKPT is a CHINESE Private Torrent Tracker for MOVIES / TV / MUSIC / GENERAL |
| `opencd` | private | Chinese | https://open.cd | cookie | OpenCD is a CHINESE Private Torrent Tracker for LOSSLESS ASIAN MUSIC |
| `vc-lib` | private | Chinese | https://pt.vclib.online | cookie | VC-Lib is a CHINESE Private Torrent Tracker for MUSIC |
| `vc-lib-api` | private | Chinese | https://pt.vclib.online | API key + passkey | VC-Lib is a CHINESE Private Torrent Tracker for MUSIC |
| `coastalcrew` | private | German | https://coastal-crew.bounceme.net | username + password | Coastal-Music-Crew (C-M-C) is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `newheaven` | private | German | https://newheaven.nl | cookie | New Heaven is a GERMAN Private tracker for MOVIES / AUDIO / TV / GENERAL |
| `thewordmusic` | private | German | https://thewordmusic.org | username + password + PIN | The Word Music is a Private GERMAN tracker for MUSIC / MOVIES / TV / GENERAL |
| `libranet` | private | Hungarian | https://libranet.org | username + password | LibraNet (LN) is a HUNGARIAN Private Torrent Tracker for EBOOKS / LOSSLESS MUSIC |
| `trackerzero` | private | Italian | https://trackerzero.it | API key + passkey | TrackerZero is an ITALIAN Private PAY2DL Torrent Tracker for MOVIES / TV / MUSIC / SOFTWARE |
| `kinozal` | semi-private | Russian | https://kinozal.me | username + password | Kinozal is a RUSSIAN Semi-Private Torrent Tracker for MOVIES / TV / MUSIC. This indexer uses torrents. |
| `kinozal-magnet` | semi-private | Russian | https://kinozal.me | username + password | Kinozal is a RUSSIAN Semi-Private Torrent Tracker for MOVIES / TV / MUSIC. This indexer uses magnet links. |
| `losslessclub` | private | Russian | https://losslessclub.com | username + password | LosslessClub is a RUSSIAN Private Torrent Tracker for High Quality Music |
| `torrenteros-api` | private | Spanish | https://torrenteros.org | API key | Torrenteros (TTR) is a SPANISH Torrent Tracker for MOVIES / TV / MUSIC |
| `hqmusic` | private | Vietnamese | https://tracker.hqmusic.info | cookie | HQMusic is a VIETNAMESE Private Torrent Tracker for MUSIC |
| `dimeadozen` | private | en-GB | http://www.dimeadozen.org | username + password | DimeADozen (EzTorrent) is a Private Torrent Tracker for BOOTLEG MUSIC |
| `indietorrents` | private | en-GB | https://www.indietorrents.com | username + password | Indietorrents is a Private Music Torrent Tracker for independent MUSIC |

### Games / software (7)

English-language (4):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `BrokenStones` | private | English | https://brokenstones.is | username + password | Broken Stones is a Private site for MacOS and iOS APPS / GAMES |
| `cgpeers` | private | English | https://cgpeers.to | cookie | CGPeers is a Private Torrent Tracker for GRAPHICS SOFTWARE / TUTORIALS / ETC |
| `phoenixproject` | private | English | https://phoenixproject.app | username + password | Phoenix Project is a Private MacOS software tracker |
| `teamos` | private | English | https://www.teamos.xyz | cookie | Team OS is a Private Torrent Tracker for SOFTWARE |

Other languages (3):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `teamctgame` | private | French | https://tctg.pm | username + password | Team CT Game (TCTG) is a FRENCH Private Torrent Tracker for MOVIES / TV / GENERAL |
| `newretro` | private | German | https://new-retro.eu | username + password + PIN | The New Retro is a GERMAN Private Torrent Tracker for MOVIES / TV / GENERAL |
| `tormac` | private | Russian | https://tormac.org | cookie | Tormac is a RUSSIAN Private Torrent Tracker for MAC SOFTWARE |

### Books / comics / audiobooks (9)

English-language (4):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `abtorrents` | private | English | https://usefultrash.net | cookie | ABtorrents (ABT) is a Private Torrent Tracker for AUDIOBOOKS |
| `bibliotik` | private | English | https://bibliotik.me | username + password | Bibliotik is a Private Torrent Tracker for EBOOKS and AUDIOBOOKS |
| `MyAnonamouse` | private | English | https://www.myanonamouse.net | - | MyAnonaMouse (MAM) is a large ebook and audiobook tracker. |
| `zootoons` | private | English | https://zootoons.org | API key | ZooToons (ZT) is a Private Torrent Tracker for cartoons, animations and comics. |

Other languages (5):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `azusa` | private | Chinese | https://azusa.wiki | cookie | Azusa (梓喵) is a CHINESE Private Torrent Tracker focusing on COMICS |
| `siqi` | private | Chinese | https://si-qi.xyz | cookie | Siqi is a CHINESE Private Tracker for HD image BOOKS and E-BOOKS |
| `xingtan` | private | Chinese | https://xingtan.one | username + password + 2FA code | Xingtan (杏坛) is a CHINESE Torrent Tracker focusing on Medical Resources EBOOKS |
| `sapibr` | private | Portuguese | https://sapibr.com | API key | SAPIbr (Toca Share) is a PORTUGUESE Private Torrent Tracker for EBOOKS / AUDIOBOOKS / COURSES |
| `booktracker` | semi-private | Russian | https://booktracker.org | username + password | BookTracker is a RUSSIAN Semi-Private Torrent Tracker for EBOOKS |

### Sports (18)

English-language (14):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `cyclingarchiveclub` | private | English | https://cyclingarchive.club | username + password | CyclingArchiveClub is a Private tracker for Professional road and Cyclocross racing VIDEOS |
| `extremebits` | private | English | https://extremebits.net | username + password | ExtremeBits is a Private Torrent Tracker for EXTREME SPORTS |
| `pwtorrents` | private | English | https://pwtorrents.net | username + password | PWTorrents (PWT) is a Private Torrent Tracker for PROFESSIONAL WRESTLING |
| `pwtorrents2fa` | private | English | https://pwtorrents.net | cookie | PWTorrents (PWT) is a Private Torrent Tracker for PROFESSIONAL WRESTLING. This indexer uses cookie login for … |
| `racing4everyone-api` | private | English | https://racing4everyone.eu | API key | Racing4Everyone (R4E) is a Private Torrent Tracker for RACING |
| `racing4us` | private | English | https://racing4us.site | username + password | Racing4us is a Private Torrent Tracker for SPORTS |
| `racingforme` | private | English | https://www.racingfor.me | API key | Racing For Me (RFM) is a Private Torrent Tracker for RACING |
| `sportscora` | private | English | https://sportscora.com | API key | SportsCora is a Private Torrent Tracker for SPORTS |
| `sportscult` | private | English | https://sportscult.org | username + password | SportsCult is a Private Torrent Tracker for SPORTS |
| `sportshd-api` | private | English | https://www.sportshd.online | API key | SportsHD is a Private Torrent Tracker for SPORTS |
| `xwtclassics` | private | English | https://xwt-classics.net | username + password | XWT-Classics is a Private Torrent Tracker for CLASSIC PROFESSIONAL WRESTLING |
| `xwtclassics2fa` | private | English | https://xwt-classics.net | cookie | XWT-Classics is a Private Torrent Tracker for CLASSIC PROFESSIONAL WRESTLING. This indexer uses cookie login … |
| `xwtorrents` | private | English | https://xtremewrestlingtorrents.net | username + password | XtremeWrestlingTorrents (XWT) is a Private Torrent Tracker for PROFESSIONAL WRESTLING / MMA |
| `xwtorrents2fa` | private | English | https://xtremewrestlingtorrents.net | cookie | XtremeWrestlingTorrents (XWT) is a Private Torrent Tracker for PROFESSIONAL WRESTLING / MMA. This indexer use… |

Other languages (4):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `pier720` | private | Russian | https://720pier.ru | cookie | 720pier is a RUSSIAN Private Torrent Tracker for HD SPORTS |
| `rgfootball` | semi-private | Russian | https://rgfootball.net | username + password | RGFootball is a RUSSIAN Sports torrent tracker. |
| `f1carreras-api` | private | Spanish (MX) | https://f1carreras.xyz | API key | F1Carreras is a SPANISH Private Torrent Tracker for Motor Racing TV Releases |
| `acrossthetasman` | private | en-AU | https://acrossthetasman.com | username + password | ATT is a Private torrent site for Rugby and other sports played in Australia |

### Adult (5)

English-language (4):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `clearjav-api` | private | English | https://clearjav.com | API key | ClearJAV is a Private Torrent Tracker for Japanese Adult Video (JAV) content from official JAV studios only. |
| `fappaizuri` | private | English | https://www.fappaizuri.me | username + password | Fappaizuri is a Private Torrent Tracker for HENTAI / JAV |
| `fappaizuri2fa` | private | English | https://www.fappaizuri.me | cookie | Fappaizuri is a Private Torrent Tracker for HENTAI / JAV. This indexer uses cookie login for 2FA. |
| `sagmire` | private | English | https://sagmire.org | API key | Sagmire is a Private Torrent Tracker for XXX |

Other languages (1):

| Definition | Type | Language | Site | Login with | About |
|---|---|---|---|---|---|
| `animeworld-api` | private | German | https://animeworld.cx | API key | AnimeWorld (AW) is a GERMAN Private Torrent Tracker for ANIME / MANGA / HENTAI |

## Adding one

**Quick, by hand**: Prowlarr (`https://prowlarr.lan`) > Indexers > Add Indexer > search the definition name > enter the login > Test > Save. Prowlarr stores the login in its own database (`arr-db`), it is not in Git and nothing else has to change. A tracker added this way is also synced to Sonarr and Radarr, but it is not declared anywhere (a rebuilt Prowlarr would not have it).

**Declarative, like p2pbg and AlaBala** (the login is a SealedSecret, the indexer is created and kept by arr-bootstrap): tell me which trackers you registered at and I wire each one:
1. its login keys go into `scripts/media-credentials.py` (a new secret, or the existing `media-credentials`), you type the values at the hidden prompt and commit the sealed file;
2. `templates/bootstrap.yaml` passes them to the job as environment variables;
3. an entry in `bootstrap.indexers` names the definition and which Prowlarr field gets which variable, for example
   `- {definition: alabala-api, flaresolverr: false, priority: 12, credentials: {apikey: ALABALA_API_KEY}}`.

Private trackers have **rules** (seeding ratio, hit-and-run, a maximum number of IPs, no VPN or no datacenter addresses). qBittorrent here pauses a torrent at ratio 1.0 (`bootstrap.qbittorrent.preferences`): raise it if a tracker demands more, and read the rules of a site before you add it.

## A word about audio languages

Sonarr and Radarr give an English-only release and a release in another audio language the **same score** (only Bulgarian audio scores, see `configarr` in `values.yaml`). Enabling Russian, Chinese, Korean, French ... trackers therefore means a Russian-dubbed 1080p can be grabbed when it is the only match for a Western title. The non-English trackers are behind the English ones in priority, which settles ties, but not a missing English release. If this shows up, the fix is a custom format that refuses other audio languages (a small Configarr change): say so and I add it.
