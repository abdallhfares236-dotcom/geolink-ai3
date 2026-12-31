# التخطيط المستمر وطابور PostgreSQL

## الحالة التشغيلية الحالية

يدعم المحرك الآن مسارين واضحين:

- **SQLite** للتطوير المحلي أو تشغيل منسّق واحد على مضيف واحد.
- **PostgreSQL مشترك** عند تمرير `database_url` إلى `ContinuousPlanningEngine` مع `PostgreSQLTaskQueue` على قاعدة البيانات نفسها. في هذا المسار تنتقل بيانات الأهداف ومراجعات الخطط وربط الوظائف وأدلة الإنجاز والأحداث إلى PostgreSQL، وتحمي انتقالات الحالة ملكية منسّق واحدة باستخدام lease وfencing token.

اختبارات GitHub Actions تعمل على runner سحابي مستضاف مع PostgreSQL 16 مؤقت، وتثبت تكامل قاعدة البيانات المعزولة. هذا **اختبار سحابي حقيقي لبيئة CI**، لكنه ليس نشر GeoLink على عدة مضيفين إنتاجيين ولا اختباراً على قاعدة بيانات مُدارة دائمة. لا تُعد بيانات الاختبار أو مفاتيح CI بديلاً عن عنوان قاعدة بيانات سحابي دائم ومصرّح به.

يجب أن يثبت اختبار القبول قبل التشغيل الإنتاجي: عمليتان مستقلتان تتنافسان على lease، عاملان أو أكثر يطالبون من الطابور المشترك، إعادة تشغيل المنسّق واستعادة حالته، استعادة dispatch بعد انقطاع بين enqueue وربط job بالخطة، واسترجاع نسخة احتياطية قبل أي cutover حقيقي. لا تُشغّل migration على بيانات المستخدمين قبل نافذة صيانة وموافقة منفصلة.


## التخطيط المستمر

يوفر `continuous_planning.py` محركاً دائماً للأهداف الطويلة:

- يقبل هدفاً استراتيجياً ومعرّف فريق مسجل ومخططاً موثوقاً (callback) يقترح خطوات محددة.
- يعيد التحقق من كل خطوة عبر `AgentTeamManager`: العامل مسجل، ونوع المهمة مسموح، والاعتماديات مرتبة ولا توجد إحالات إلى خطوات غير سابقة.
- يحفظ الهدف وإصدارات الخطة وربط الخطوات بوظائف الطابور وسجل الأحداث في SQLite محلياً افتراضياً، أو في PostgreSQL المشترك عند تفعيل `database_url` مع طابور PostgreSQL على القاعدة نفسها.
- يرسل الخطوات الجذرية الجاهزة فقط، بحد توازٍ افتراضي قدره 4 خطوات ويمكن ضبطه حتى 64. لا تُفتح الاعتماديات إلا من سجل طابور فعلي بحالة `completed`، ولا تُعاد جدولة الخطوات المرتبطة بطابور بالفعل.
- `advance(goal_id, builder)` يحدّث حالة التنفيذ، ويُنشئ مراجعة جديدة عند الفشل، مع منع تغيير تعريف أي خطوة مكتملة سابقاً. ويتيح `advance_all(builder, max_goals=...)` تشغيل دورة محدودة على الأهداف النشطة من مجدول خارجي.
- لا يدّعي المحرك أن النموذج أكمل مهمة؛ سجل الطابور هو مصدر الحقيقة.

يوفر `model_plan_builder.py` محولاً صارماً لخطط JSON المقترحة من نموذج. يُحقن فيه مولّد موثوق؛ ويمكن أن يكون هذا المولّد مسار مهمة يمر عبر موافقة المزود والميزانية. لا يُعامل نص النموذج تفويضاً لاختيار عامل أو صلاحية أو ميزانية: يعيد `AgentTeamManager` التحقق من كل worker_id وtask_type والاعتماديات قبل إدخال أي مهمة للطابور، ويرفض محرك التخطيط مفاتيح الأسرار داخل payloads. يجب أن تكون وجهات العمال وأنواع المهام مسجلة مسبقاً. يتيح `build_default_service(additional_workers=[(WorkerDefinition, trusted_handler), ...])` تسجيل عمال اختصاصيين إضافيين، كما يوفر `create_model_worker_handler(WorkerDefinition, ...)` معالجاً متخصصاً يضبط النموذج الافتراضي وفق `model_provider` المعلن للعامل. يجب أن تكون handlers موثوقة ومراجعة. يرفض `create_model_worker_handler` إنشاء عامل افتراضي لمزود مدفوع ما لم تُمرر موافقة موثوقة ودفتر ميزانية ومصدرا quote/settlement؛ كما يغلّف التنفيذ بحاجز الميزانية. لا يغلّف المصنع handlers المخصصة تلقائياً، لذا يجب على التطبيق إحاطتها بنفس الضوابط.

## واجهة الطابور وتعدد الخوادم

- `queue_backend.py` يحدد العقد البنيوي المشترك.
- `SQLiteTaskQueue` يبقى خيار التطوير المحلي على مضيف واحد، وليس طابوراً موزعاً.
- `PostgreSQLTaskQueue` يستخدم معاملات PostgreSQL و`FOR UPDATE SKIP LOCKED` لتوزيع المطالبات بين العمال، ومفتاح idempotency فريداً، وlease token fencing، ومهل ملكية محسوبة بساعة قاعدة البيانات، وتحديثات ذرية للحالات.
- عند إعادة استخدام مفتاح idempotency بمحتوى مختلف، يرفض كلا الطابورين PostgreSQL وSQLite العملية؛ لا يتحول المفتاح نفسه إلى مهمة مختلفة بصمت.
- يتطلب PostgreSQL، وSQLAlchemy 2، وpsycopg 3. لا توجد أسرار أو عناوين اتصال داخل payloads.

إعداد عامل PostgreSQL:

```bash
GEOLINK_QUEUE_BACKEND=postgresql
GEOLINK_DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE
```

للاستخدام المحلي:

```bash
GEOLINK_QUEUE_BACKEND=sqlite
GEOLINK_DB_PATH=data/geolink_jobs.sqlite3
```

لا تضع عنوان قاعدة البيانات في Git أو في سجل المهمة. مرّره من مدير أسرار بيئة النشر.

## ميزانيات التنفيذ متعدد الخوادم

يوفر `postgres_budget_ledger.py` دفتر ميزانيات مشتركاً عبر PostgreSQL، مع قفل حسابات المشروع والتشغيل بترتيب ثابت، وحجز ذري، ومنع تكرار الحجز، وتسوية/تحرير متكرر آمن. يطبّق `budget_ledger_backend.py` عقداً مشتركاً بين دفتر SQLite المحلي ودفتر PostgreSQL. عند تشغيل عمال متعددين على مضيفين مختلفين، مرّر نسخة `PostgreSQLBudgetLedger` المشتركة إلى `build_default_service(budget_ledger=...)`، مع موافقات المهام ومصادر عروض الأسعار والتسوية الموثوقة. لا تستخدم دفاتر SQLite مستقلة لكل عامل لفرض سقف إنفاق عالمي.

دفتر الميزانية PostgreSQL يستخدم نفس عنوان قاعدة البيانات/المخطط، لكنه ليس مفعلاً تلقائياً من متغيرات البيئة لأن quote/settlement resolvers ومصدر الموافقات يجب أن تُحقن من طبقة تطبيق موثوقة. يرفض `build_default_service` أي موافقة مدفوعة موثوقة إذا لم يُمرر دفتر ميزانية ومصدرا quote/settlement؛ لا يمكن تفعيل مسار الدفع بالموافقة وحدها.

## الاختبارات

- `test_continuous_planning.py` يغطي الجذور والاعتماديات والتوازي المحدود وإعادة التخطيط وحفظ الإنجاز المثبت.
- `test_model_plan_builder.py` يغطي مخطط JSON المقترح من النموذج ورفض البنى غير الموثوقة.
- `test_planning_service.py` يغطي دورات التشغيل المتكررة وحدود الإعدادات.
- `test_postgres_task_queue.py` و`test_postgres_budget_ledger.py` و`test_postgres_planner_lease.py` اختبارات تكامل حقيقية؛ تتخطى نفسها ما لم تضبط `GEOLINK_TEST_POSTGRES_URL` على قاعدة اختبار مخصصة قابلة لإنشاء/حذف schema فيها.
- لا تُعد اختبارات PostgreSQL ناجحة لمجرد أن الاختبارات تخطتها. يلزم تشغيلها على خدمة PostgreSQL فعلية قبل اعتماد التعدد متعدد الخوادم إنتاجياً.

## الحدود الحالية

محرك `ContinuousPlanningEngine` يدعم PostgreSQL المشترك مع lease/fencing كما هو موضح أعلاه، مع إبقاء SQLite خياراً محلياً. المنسق القديم `TeamRunCoordinator` ما زال مرتبطاً ببيانات SQLite المحلية ويرفض طوابير PostgreSQL صراحة؛ استخدم `ContinuousPlanningEngine` مع PostgreSQL للتشغيل متعدد المضيفين. سجل تسليم المهام الخارجي وسجل استخدام النماذج ما زالا يحتاجان إلى تكامل مخزن مشترك مستقل قبل اعتبار كل بيانات المؤسسة متعددة المضيفين. التوسع إلى فرق متعددة يتطلب تسجيل handlers موثوقة لكل task type، وحقن موافقات ومصادر عروض وتسوية موثوقة لكل مهمة. لا يفعّل هذا التغيير اتصالات مزودين مدفوعة من تلقاء نفسه.


### Local planner transition serialization

The planning engine serializes state-changing operations with a re-entrant lock shared
by threads using the same engine instance. This closes the in-process race where two
threads could read the same active-plan snapshot and independently calculate dispatch
capacity. It does **not** coordinate separate processes or hosts, and it does not make
the SQLite planning metadata a shared distributed control plane. Keep exactly one
single planner control-plane owner at a time. PostgreSQL queue workers may run on multiple
hosts independently. For a PostgreSQL control plane, configure ContinuousPlanningEngine
with database_url and a PostgreSQLTaskQueue against the same database; goals, revisions,
job mappings, completion evidence, and append-only events then live in PostgreSQL.


## PostgreSQL planner lease primitive

يوفر `postgres_planner_lease.py` طبقة ملكية موزعة مستقلة باسم lease ثابت، باستخدام ساعة PostgreSQL وعمليات ذرية. كل استحواذ بعد انتهاء lease يزيد `fencing_token` رتيباً؛ لا يستطيع المالك القديم تجديد lease أو تحريره بعد انتقال الملكية. يجب أن يحتفظ المنسّق بالرمز ويعيد التحقق منه قبل كل انتقال حالة محمي.

**تكامل التخطيط الموزع:** عند إنشاء `ContinuousPlanningEngine` باستخدام `database_url` مع `PostgreSQLTaskQueue` على قاعدة البيانات نفسها، تُخزّن goals/revisions/job mappings/completion evidence/events في PostgreSQL. كل انتقال تغييري يستحوذ على lease، وكل INSERT/UPDATE/DELETE يتحقق من owner وfencing token ويأخذ قفل صف lease داخل المعاملة ذاتها قبل الكتابة. هذا يوفر منسّقاً نشطاً واحداً في اللحظة الواحدة مع إمكانية انتقال الملكية بين المضيفين؛ لا يعني تشغيل منسّقين يكتبان بالتوازي. اختبارات `test_postgres_continuous_planning.py` تغطي استعادة الحالة بعد إعادة إنشاء المحرك، تنافس مالكين، ورفض كتابة برمز fencing قديم. لا تنفذ هذه الاختبارات أي migration إنتاجية.


### Shared PostgreSQL planning metadata

To use a shared control plane, instantiate `PostgreSQLTaskQueue` and
`ContinuousPlanningEngine(manager, database_url=..., planner_owner_id=...)` against
the same PostgreSQL database. The engine creates normalized goal, revision, job,
completion-evidence, and append-only event tables. SQLite remains the default for
local/offline development.

Every mutating planner transition obtains a database-backed lease. A heartbeat renews
ownership during long model-planning callbacks. Each planning INSERT/UPDATE/DELETE
checks the exact owner and fencing token and takes a shared row lock on the lease record
in the same transaction before writing. A stale owner is rejected even if it resumes
after a lease takeover. The lease is released after each bounded transition; only one
planner transition owner can be active at a time, while queue workers may run
concurrently across hosts.

The integration tests create and drop an isolated PostgreSQL schema. They verify state
survives engine recreation, two planner owners cannot transition concurrently, and a
stale fencing token cannot write metadata. Do not point these tests at a production
database.


## Model selection persistence and approval

`TaskRequest.model_name` is part of the validated task contract and its serialized
representation. Queue payload persistence therefore preserves the selected model through
worker retries and recovery on both SQLite and PostgreSQL queue backends. The model
adapter forwards that identifier to the gateway only after provider policy checks.

For credentialed providers, an explicit model identifier must also appear in the trusted
task approval's `allowed_models` set. The worker environment can provide this exact
allowlist through `GEOLINK_APPROVED_MODELS` (comma-separated). The trusted budget quote
resolver receives the complete TaskRequest, including `model_name`, and must price the
specific approved model. A provider approval without an explicit model allowlist cannot
authorize arbitrary model overrides. No model inference is performed by these tests.


### Free-only provider routing

The provider registry distinguishes `none`, `paid`, and `free_only` billing modes.
OpenRouter is a credentialed free-only route: it requires a task-scoped trusted
`allow_free_calls` approval, an explicit provider allowlist, a concrete model ID ending
in `:free`, and an exact model ID in `allowed_models`. It never falls back to a paid
model. Free-only execution bypasses monetary reservation; paid providers still require
the trusted quote, reservation, and settlement path. The worker environment exposes
independent `GEOLINK_ALLOW_FREE_CALLS` and `GEOLINK_ALLOW_PAID_CALLS` switches, plus
`GEOLINK_APPROVED_MODELS` for exact model allowlisting. Tests use fake gateways only.


The model gateway never switches from one provider to another implicitly. A provider
failure returns a failure for the selected provider; selecting a second provider
requires a new task request and its own trusted approval/budget policy. This prevents
legacy Gemini-to-Groq fallback behavior from bypassing task-scoped authorization.


Planner-dispatched model tasks carry a bounded `_geolink` correlation envelope
(team, run, step, and dependency identifiers). The shared task-payload validator
accepts only this exact metadata shape; it is used for tracing and planning-state
reconciliation only and never grants provider permissions, model allowlists, or budget
authority. This keeps the planner-to-worker path compatible with the same approval
and budget checks used for directly submitted model tasks.


## Explicit SQLite-to-PostgreSQL cutover

`postgres_planning_migration.migrate_sqlite_planning_to_postgres` copies the five
planning metadata tables and, when supplied, the SQLite `geolink_jobs` table into the
same PostgreSQL database. It preserves job IDs so plan mappings remain valid, checks
for conflicting target rows, and is idempotent when source and target records match.
If a queue database is not supplied, every planning job mapping must already resolve
to a job in the target PostgreSQL queue.

Before a real cutover, stop the SQLite planner and all SQLite queue workers, take
backups of both SQLite files, then run the migration from a trusted operator process
using the PostgreSQL URL from environment configuration. Running SQLite jobs are
requeued and their old lease tokens are discarded; exhausted jobs are marked failed.
This prevents an old worker from completing a job in the new queue. After migration,
start the PostgreSQLTaskQueue workers and ContinuousPlanningEngine against the same
PostgreSQL database. Do not run this migration against production until a separate
operator-approved maintenance window and backup/restore rehearsal.

Example invocation:

```python
import os
from postgres_planning_migration import migrate_sqlite_planning_to_postgres

report = migrate_sqlite_planning_to_postgres(
    "data/continuous_plans.sqlite3",
    os.environ["GEOLINK_DATABASE_URL"],
    source_queue_path="data/geolink_jobs.sqlite3",
)
print(report)
```

The migration code is covered by PostgreSQL integration tests using disposable schemas;
no real user database was migrated during development.


## Worker crash and restart recovery — Round 4

The PostgreSQL queue recovers a running task after its lease expires. A replacement worker claims the same durable row under a new lease token; the attempt counter advances exactly once. A late completion, heartbeat, or failure from the crashed worker is rejected by the fencing token and the database-time lease check. If the attempt ceiling has already been reached, the next claim cycle marks the expired task terminally failed instead of retrying forever.

The Round 4 PostgreSQL acceptance tests simulate process death by expiring a lease in an isolated schema, then race two replacement workers against the same task. They require exactly one replacement claim, a changed fencing token, rejection of the stale worker, and successful completion by the new owner. A separate test verifies terminal failure at the attempt ceiling.

This proves the queue's bounded crash-recovery contract in a disposable PostgreSQL integration environment. It does not by itself prove that a production worker supervisor, scheduler, or always-on multi-host deployment is running.


Run the focused crash-recovery acceptance checks with `python -m pytest -q test_postgres_task_queue.py -k 'crashed_worker'`; the full baseline CI remains the merge gate.
