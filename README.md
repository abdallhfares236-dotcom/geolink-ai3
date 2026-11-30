# GeoLink AI

منظومة ذكاء اصطناعي معيارية متعددة النماذج لإدارة المشاريع، تطوير البرمجيات، الاختبار، والتنفيذ المنضبط وفق مبدأ **الحد الأدنى للصلاحيات (`Least Privilege`)**، و**العزل بين المشاريع**، ودعم **وضع المحاكاة المجاني (`MOCK`)** إلى جانب **التواصل الشبكي الحقيقي (`LIVE`)** ضمن سقف ميزانية مضبوط.

## بنية المستودع
* `geolink_core_and_gateway.py`: الإعدادات، المحرك الرياضي، العقود، الذاكرة المقسّمة، الأدوات، الموصلات (`Gemini`, `OpenAI`, `DeepSeek`, `GitHub`)، وبوابة النماذج (`ModelGateway`).
* `geolink_agents_and_orchestrator.py`: المنسّق (`GeoLinkOrchestrator`)، المشرف (`SupervisorAgent`)، التطوير المنضبط (`ControlledEvolutionEngine`)، مصنع الوكلاء والتقييم، التوزيع التلقائي، وفريق الوكلاء الـ16.
* `run_geolink_scenario.py`: سيناريو عملي متكامل يوضح دورة حياة مشروع كاملة، توزيع المهام على الوكلاء، وتطبيق بوابات الحوكمة.
* `test_geolink_all.py`: اختبارات `pytest` الشاملة لوضع `MOCK` المجاني واختبارات الشبكة الحية (`LIVE`) المشروطة بالمفاتيح.
* `.github/workflows/ci.yml`: خط التكامل المستمر (`CI`) لتشغيل الاختبارات والسيناريو العملي تلقائياً عند كل دفع.

## أوامر التشغيل والاختبار

### 1. وضع `MOCK` المجاني (بدون شبكة أو تكلفة)
```bash
GEOLINK_MODE=mock GEOLINK_LIVE_NETWORK=0 GEOLINK_BUDGET_CAP_USD=0.0 PYTHONPATH=. pytest test_geolink_all.py -v -k "not live_network"
GEOLINK_MODE=mock GEOLINK_LIVE_NETWORK=0 GEOLINK_BUDGET_CAP_USD=0.0 PYTHONPATH=. python run_geolink_scenario.py
