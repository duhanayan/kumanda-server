# Katkı rehberi

## Dal yapısı

| Dal | Amaç |
|---|---|
| `main` | Yayınlanmış, kararlı sürüm. Doğrudan commit yok; sadece `develop`'tan sürüm birleştirmesi. Her birleştirme `vX.Y.Z` etiketi alır. |
| `develop` | Entegrasyon dalı. Özellik dalları buraya pull request ile birleşir. |
| `feature/<kisa-ad>` | Yeni özellik. `develop`'tan açılır. |
| `fix/<kisa-ad>` | Hata düzeltmesi. `develop`'tan açılır. |
| `hotfix/<kisa-ad>` | Yayındaki acil düzeltme. `main`'den açılır, hem `main` hem `develop`'a birleşir. |

## Commit mesajları

[Conventional Commits](https://www.conventionalcommits.org/) biçimi:

```
feat(lobby): özel oyunda bot zorluğu değiştirme
fix(chat): lobi değişince eski sohbet odası kullanılıyordu
docs(api): /api/bots ucunu belgele
refactor(lcu): istek yeniden deneme mantığını ayır
```

Türler: `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `perf`, `style`.

## API değişiklikleri

Mobil uygulama `docs/API.md`'deki sözleşmeye güvenir. Bir alanı kaldırmak veya anlamını
değiştirmek **kırıcı değişikliktir**: önce yeni alanı ekleyin, uygulama güncellenince
eskisini kaldırın. Her API değişikliği aynı PR'da `docs/API.md`'yi günceller.
