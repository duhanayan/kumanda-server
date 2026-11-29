# Kumanda Server

League of Legends istemcisini telefondan yönetmek için bilgisayarda çalışan köprü sunucu.
Bilgisayardaki League istemcisinin yerel API'sine (LCU) bağlanır ve telefona sade bir
JSON API sunar. Mobil uygulama: [`kumanda-app`](https://github.com/duhanayan/kumanda-app).

```
📱 kumanda-app  ── Wi-Fi ──▶  💻 kumanda-server  ──▶  🎮 League istemcisi (LCU)
```

## Çalıştırma

Gereken tek şey Python 3.10+ (dış paket yok).

```bash
python3 server.py
```

Açılışta terminalde telefondan açılacak adres ve **erişim kodu** yazar
(`http://<bilgisayar-ip>:8765/?k=<kod>`). Kod `.kumanda_key` dosyasında saklanır ve
sunucu yeniden başlasa da değişmez. Telefon ile bilgisayar aynı ağda olmalı.

## Özellikler

- Lobi kurma, mod değiştirme, rol seçimi, sıraya girme, maçı kabul etme
- Şampiyon seçimi: gösterme, yasaklama, kilitleme, rol/sıra/şampiyon değişimi
- Sihirdar büyüleri, rün sayfaları, önerilen rünler, rün düzenleyici, kostümler
- Maç öncesi analiz (lig, form, şampiyon performansı, ustalık)
- Arkadaşlar, sohbet, lobi sohbeti, davetler
- Özel oyun botları
- **Otomatik mod**: kabul / yasakla / seç / rün-büyü uygula (sunucuda çalışır,
  telefon kilitliyken de)
- `web/` altında tarayıcıdan açılan yedek arayüz

API ayrıntıları: [`docs/API.md`](docs/API.md). Katkı ve dal yapısı:
[`CONTRIBUTING.md`](CONTRIBUTING.md).

## Notlar

- LCU, Riot'un resmi olarak desteklemediği bir yerel API'dir; istemci güncellemeleri
  bazı uçları bozabilir.
- Oyuncunun normalde göremeyeceği bilgiyi veren özellikler (ör. rakip bekleme süresi
  takibi) Riot kurallarına aykırıdır ve eklenmez.
- `debug/champselect.jsonl` şampiyon seçimi ham verisini yerel olarak kaydeder
  (oyuncu adları içerir, paylaşmayın; depoya girmez).
