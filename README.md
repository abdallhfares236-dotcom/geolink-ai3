# GeoLink AI

منظومة ذكاء اصطناعي معيارية متعددة النماذج لإدارة المشاريع، تطوير البرمجيات، الاختبار، والتنفيذ المنضبط وفق مبدأ **الحد الأدنى للصلاحيات (`Least Privilege`)**، و**العزل بين المشاريع**، ودعم **وضع المحاكاة المجاني (`MOCK`)** إلى جانب **التواصل الشبكي الحقيقي (`LIVE`)** ضمن سقف ميزانية مضبوط.

## البنية المجمّعة
* `geolink_core_and_gateway.py`: الإعدادات، المحرك الرياضي، العقود، الذاكرة المقسّمة، الأدوات، الموصلات (`Gemini`, `OpenAI`, `DeepSeek`, `GitHub`)، وبوابة النماذج (`ModelGateway`).
* `geolink_agents_and_orchestrator.py`: المنسّق (`GeoLinkOrchestrator`)، المشرف (`SupervisorAgent`)، التطوير المنضبط (`ControlledEvolutionEngine`)، مصنع الوكلاء والتقييم، التوزيع التلقائي، وفريق الوكلاء الـ16.
* `test_geolink_all.py`: اختبارات شاملة لوحدات النواة والوكلاء والحوكمة ووضع `MOCK`، بالإضافة إلى اختبارات شبكة حية (`LIVE`) مشروطة بالمفاتيح.

## تشغيل اختبارات `pytest`

### 1. وضع `MOCK` المجاني (بدون شبكة أو تكلفة)
```bash
GEOLINK_MODE=mock GEOLINK_LIVE_NETWORK=0 GEOLINK_BUDGET_CAP_USD=0.0 PYTHONPATH=. pytest test_geolink_all.py -v -k "not live_network"
