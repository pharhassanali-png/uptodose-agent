# أدوات اختيارية تحتاج سيرفر — Optional self-hosted tools

النظام الأساسي (التوليد، التصميم، الموافقة على تيليغرام، النشر بالـ API الرسمي) يشتغل **مجاناً على GitHub Actions بدون سيرفر**.
الأدوات التالية اختيارية لما يصير عندك جهاز أو سيرفر شغّال 24 ساعة.

| الأداة | الرخصة (تم التحقق) | تحتاج | الدور المقترح |
|---|---|---|---|
| **n8n** | Sustainable Use License (fair-code): مجاني للاستخدام الشخصي والداخلي، ممنوع بيعه كخدمة | Docker | أتمتة إضافية: مثلاً زر/جدول يشغّل `Generate weekly posts` عبر GitHub API، أو تنبيهات |
| **Postiz** | AGPL-3.0 | Docker + Postgres + Redis + Temporal (يُنصح 4 vCPU / 8GB) | تقويم وجدولة لمنصات ثانية (Facebook, LinkedIn, X…) |

## n8n
```bash
cd deploy/n8n && docker compose up -d     # ثم افتح http://localhost:5678
```
لتشغيل المولّد من n8n: عقدة **HTTP Request** ← `POST https://api.github.com/repos/<owner>/uptodose-agent/actions/workflows/generate.yml/dispatches`
مع Header `Authorization: Bearer <fine-grained token: Actions read/write>` و Body: `{"ref":"main","inputs":{"mode":"week"}}`.

## Postiz
استخدم ملف التشغيل الرسمي: <https://github.com/gitroomhq/postiz-docker-compose> (لا ننسخه هنا حتى تبقى التحديثات الأمنية من المصدر).
- **لا تربط Postiz بنفس حساب إنستغرام للنشر الآلي** — حتى ما يصير نشر مزدوج أو نشر بدون موافقة تيليغرام. استخدمه للمنصات الثانية، وارفع له ملف `*-carousel.zip` اللي يوصلك على تيليغرام بعد موافقتك.
- إذا عدّلت كود Postiz وشغّلته كخدمة للآخرين، رخصة AGPL تلزمك بنشر تعديلاتك.

## قاعدة ثابتة
أي أداة تضيفها لازم تمر بنفس البوابة: **لا نشر لمحتوى طبي بدون ✅ منك على تيليغرام.**
