import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/auth/auth_gate.dart';
import 'package:mobile/auth/preview_auth_service.dart';
import 'package:mobile/main.dart';
import 'package:mobile/profile/persona_models.dart';
import 'package:mobile/records/record_models.dart';
import 'package:mobile/records/record_service.dart';
import 'package:mobile/services/api_client.dart';
import 'package:mobile/services/backend_service.dart';
import 'package:mobile/settings/consent_history.dart';
import 'package:mobile/settings/settings_screen.dart';

import 'persona_test_support.dart';
import 'sc12_test.dart' show openMenu;

Map<String, Object?> recordJson(
  String id, {
  String? consentAt = '2026-11-03T05:20:00Z',
  String status = 'ready',
  String persona = 'p1',
}) => {
  'id': id,
  'persona_id': persona,
  'kind': 'text',
  'original_name': '$id.txt',
  'mime_type': 'text/plain',
  'size_bytes': 10,
  'status': status,
  'consent_at': consentAt,
  'consent_version': 'records-personalization-v1',
  'consent_scopes': ['personalization'],
  'created_at': '2026-11-03T05:20:00Z',
  'updated_at': '2026-11-03T05:20:00Z',
};

/// An account signed in with the real (non-preview) services.
class _RealLoginAuth extends SyntheticAuth {
  @override
  bool get isPreview => false;
}

/// Preview records of one account whose list can be held: while [gate] is
/// set, `list()` waits for it, then answers with the records uploaded so far.
class _HeldRecords extends PreviewRecordService {
  Completer<void>? gate;

  @override
  Future<List<RecordEntry>> list() async {
    final held = gate;
    if (held != null) await held.future;
    return super.list();
  }
}

Future<void> uploadPreview(
  WidgetTester tester,
  PreviewRecordService records,
  String name,
) => tester.runAsync(
  () => records.upload(
    RecordUpload(
      file: RecordFile(
        name: name,
        sizeBytes: 10,
        openRead: () => Stream.value(List.filled(10, 65)),
      ),
      consentAt: DateTime.utc(2026, 11, 3, 5, 20),
      consentVersion: records.policy.consentVersion,
    ),
    () {},
  ),
);

/// Pages answered in order; a [Completer] holds its page until completed, an
/// error is thrown.
class _ScriptedConsents implements ConsentHistoryService {
  _ScriptedConsents(this.answers);
  final List<Object> answers;
  final offsets = <int>[];

  @override
  Future<ConsentHistoryPage> page({required int offset}) async {
    offsets.add(offset);
    final answer = answers.removeAt(0);
    if (answer is Completer<ConsentHistoryPage>) return answer.future;
    if (answer is ConsentHistoryPage) return answer;
    throw answer;
  }
}

ConsentRecord consent(String id, {DateTime? at, String? name}) => ConsentRecord(
  id: id,
  name: name ?? '$id.txt',
  createdAt: DateTime.utc(2026, 11, 3, 5, 20),
  consentAt: at,
);

/// How the sheet writes [at]: device time zone, `YYYY.MM.DD HH:mm`.
String consentLine(DateTime at) {
  final local = at.toLocal();
  String two(int n) => n.toString().padLeft(2, '0');
  return '동의 시각 · ${local.year}.${two(local.month)}.${two(local.day)} '
      '${two(local.hour)}:${two(local.minute)}';
}

/// Opens the consent sheet. With [held] the first page is still pending, so
/// the spinner keeps animating and the sheet is only pumped until it is open.
Future<void> showSettings(
  WidgetTester tester,
  ConsentHistoryService service, {
  bool held = false,
}) async {
  await tester.pumpWidget(
    MaterialApp(home: SettingsScreen(isDemo: true, consentHistory: service)),
  );
  if (!held) return openMenu(tester, '기록 사용 동의 내역');
  await tester.tap(find.text('기록 사용 동의 내역'));
  await tester.pump();
  await tester.pump(const Duration(seconds: 1));
}

Future<void> tapButton(WidgetTester tester, String label) async {
  final button = find.widgetWithText(OutlinedButton, label);
  await tester.ensureVisible(button);
  await tester.pumpAndSettle();
  await tester.tap(button);
  await tester.pumpAndSettle();
}

void main() {
  group('ApiConsentHistoryService', () {
    Future<(ApiConsentHistoryService, List<http.Request>)> api(
      Future<http.Response> Function(http.Request request) handler, {
      int pageSize = 2,
    }) async {
      final auth = SyntheticAuth();
      addTearDown(auth.dispose);
      await auth.signIn(
        PreviewAuthService.emails.first,
        PreviewAuthService.password,
      );
      final requests = <http.Request>[];
      final client = MockClient((request) {
        requests.add(request);
        return handler(request);
      });
      addTearDown(client.close);
      return (
        ApiConsentHistoryService(
          ApiClient(
            backend: BackendService(auth),
            baseUrl: Uri.parse('http://localhost:8000'),
            client: client,
          ),
          pageSize: pageSize,
        ),
        requests,
      );
    }

    test('asks the whole account page by page and skips deleting', () async {
      final (service, requests) = await api(
        (request) async => jsonResponse({
          'items': [recordJson('a'), recordJson('gone', status: 'deleting')],
          'limit': 2,
          'offset': 0,
        }),
      );
      final page = await service.page(offset: 0);
      expect(requests.single.method, 'GET');
      expect(requests.single.url.path, '/records');
      expect(requests.single.url.queryParameters, {
        'limit': '2',
        'offset': '0',
      });
      expect(requests.single.headers['Authorization'], isNotNull);
      expect(page.items.map((r) => r.id), ['a']);
      // A full page may continue; the next offset counts the skipped record.
      expect(page.nextOffset, 2);
      final record = page.items.single;
      expect(record.name, 'a.txt');
      expect(record.consentAt, DateTime.utc(2026, 11, 3, 5, 20));
    });

    test('a short page ends the list; missing consent stays null', () async {
      final (service, _) = await api(
        (request) async => jsonResponse({
          'items': [
            recordJson('a', consentAt: null),
            {...recordJson('b'), 'consent_at': 'not a date'},
          ],
          'limit': 3,
          'offset': 4,
        }),
        pageSize: 3,
      );
      final page = await service.page(offset: 4);
      expect(page.nextOffset, isNull);
      expect(page.items.map((r) => r.consentAt), [null, null]);
    });

    test('a malformed answer or server error fails the page', () async {
      final (broken, _) = await api(
        (request) async => jsonResponse({
          'items': [
            {'id': 'a'},
          ],
        }),
      );
      await expectLater(broken.page(offset: 0), throwsFormatException);
      final (failing, _) = await api(
        (request) async => jsonResponse({
          'error': {'code': 'INTERNAL_ERROR'},
        }, 500),
      );
      await expectLater(
        failing.page(offset: 0),
        throwsA(isA<BackendFailure>()),
      );
    });
  });

  group('consent sheet', () {
    testWidgets('loads, then lists records without a total count', (
      tester,
    ) async {
      final first = Completer<ConsentHistoryPage>();
      final service = _ScriptedConsents([first]);
      await showSettings(tester, service, held: true);
      expect(find.text('동의 내역을 불러오는 중이에요'), findsOneWidget);
      first.complete(
        ConsentHistoryPage(
          items: [
            consent('a', at: DateTime.utc(2026, 11, 3, 5, 20)),
            consent('b'),
          ],
        ),
      );
      await tester.pumpAndSettle();
      expect(service.offsets, [0]);
      // Only the file name and the consent time, as SC-12 plans.
      expect(find.text('a.txt'), findsOneWidget);
      expect(
        find.text(consentLine(DateTime.utc(2026, 11, 3, 5, 20))),
        findsOneWidget,
      );
      expect(find.textContaining('사용 범위 ·'), findsNothing);
      expect(find.textContaining('문구 버전'), findsNothing);
      expect(find.textContaining('대화 상대 ·'), findsNothing);
      // A record without consent time is never shown as consented.
      expect(find.text('b.txt'), findsOneWidget);
      expect(find.text('동의 정보 미제공'), findsOneWidget);
      expect(find.text('동의 시각 · '), findsNothing);
      expect(find.textContaining('건'), findsNothing);
      expect(find.text('더 불러오기'), findsNothing);
      expect(find.text('동의 내역을 아직 확인할 수 없어요'), findsNothing);
    });

    testWidgets('an empty account shows the empty state', (tester) async {
      await showSettings(
        tester,
        _ScriptedConsents([const ConsentHistoryPage(items: [])]),
      );
      expect(find.text('아직 올린 기록이 없어요'), findsOneWidget);
      expect(find.textContaining('회원가입 시 개인 기록 처리 동의'), findsOneWidget);
    });

    testWidgets('a failed first load retries', (tester) async {
      final service = _ScriptedConsents([
        const BackendFailure(BackendFailureKind.network, retryable: true),
        ConsentHistoryPage(items: [consent('a', at: DateTime.utc(2026))]),
      ]);
      await showSettings(tester, service);
      expect(find.text('동의 내역을 불러오지 못했어요'), findsOneWidget);
      expect(find.text('연결 상태를 확인하고 다시 시도해 주세요.'), findsOneWidget);
      expect(find.text('아직 올린 기록이 없어요'), findsNothing);
      await tapButton(tester, '다시 시도');
      expect(service.offsets, [0, 0]);
      expect(find.text('a.txt'), findsOneWidget);
      expect(find.text('동의 내역을 불러오지 못했어요'), findsNothing);
    });

    testWidgets('loads more, keeps records on failure and drops repeats', (
      tester,
    ) async {
      final at = DateTime.utc(2026);
      final service = _ScriptedConsents([
        ConsentHistoryPage(
          items: [
            consent('a', at: at),
            consent('b', at: at),
          ],
          nextOffset: 2,
        ),
        StateError('synthetic'),
        ConsentHistoryPage(
          // A record added meanwhile pushed 'b' onto this page again.
          items: [
            consent('b', at: at),
            consent('c', at: at),
          ],
        ),
      ]);
      await showSettings(tester, service);
      await tapButton(tester, '더 불러오기');
      expect(find.text('a.txt'), findsOneWidget);
      expect(find.text('b.txt'), findsOneWidget);
      expect(find.text('더 불러오지 못했어요. 잠시 후 다시 시도해 주세요.'), findsOneWidget);
      await tapButton(tester, '다시 시도');
      expect(service.offsets, [0, 2, 2]);
      expect(find.text('b.txt'), findsOneWidget);
      expect(find.text('c.txt'), findsOneWidget);
      expect(find.textContaining('더 불러오지 못했어요'), findsNothing);
      expect(find.widgetWithText(OutlinedButton, '더 불러오기'), findsNothing);
    });

    testWidgets('loading more cannot be started twice', (tester) async {
      final more = Completer<ConsentHistoryPage>();
      final service = _ScriptedConsents([
        ConsentHistoryPage(
          items: [consent('a', at: DateTime.utc(2026))],
          nextOffset: 1,
        ),
        more,
      ]);
      await showSettings(tester, service);
      final button = find.widgetWithText(OutlinedButton, '더 불러오기');
      await tester.ensureVisible(button);
      await tester.pumpAndSettle();
      await tester.tap(button);
      await tester.pump();
      final busy = find.widgetWithText(OutlinedButton, '불러오는 중…');
      expect(tester.widget<OutlinedButton>(busy).onPressed, isNull);
      more.complete(const ConsentHistoryPage(items: []));
      await tester.pumpAndSettle();
      expect(service.offsets, [0, 1]);
    });

    testWidgets('an answer after the sheet closed is dropped', (tester) async {
      final first = Completer<ConsentHistoryPage>();
      await showSettings(tester, _ScriptedConsents([first]), held: true);
      await tester.ensureVisible(find.text('닫기'));
      await tester.pump(const Duration(seconds: 1));
      await tester.tap(find.text('닫기'));
      await tester.pumpAndSettle();
      expect(find.text('동의 내역을 불러오는 중이에요'), findsNothing);
      first.complete(ConsentHistoryPage(items: [consent('a')]));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(find.text('a.txt'), findsNothing);
    });

    testWidgets('long names and many records fit a small screen', (
      tester,
    ) async {
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(320, 568);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.view.resetPhysicalSize);
      final longName = '${List.filled(120, '기록').join()}.txt';
      await tester.pumpWidget(
        MaterialApp(
          builder: (context, child) => MediaQuery(
            data: MediaQuery.of(context)
                .copyWith(textScaler: TextScaler.linear(1.8)),
            child: child!,
          ),
          home: SettingsScreen(
            isDemo: true,
            consentHistory: _ScriptedConsents([
              ConsentHistoryPage(
                items: [
                  consent('long', name: longName, at: DateTime.utc(2026)),
                  for (var i = 0; i < 30; i++)
                    consent('r$i', at: DateTime.utc(2026)),
                ],
                nextOffset: 31,
              ),
            ]),
          ),
        ),
      );
      await openMenu(tester, '기록 사용 동의 내역');
      expect(tester.takeException(), isNull);
      expect(find.text(longName), findsOneWidget);
      final button = find.widgetWithText(OutlinedButton, '더 불러오기');
      await tester.ensureVisible(button);
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(find.text('r29.txt'), findsOneWidget);
    });
  });

  testWidgets('a preview login lists the preview records of its partners', (
    tester,
  ) async {
    final auth = PreviewAuthService();
    addTearDown(auth.dispose);
    await auth.signIn(
      PreviewAuthService.emails.first,
      PreviewAuthService.password,
    );
    final records = PreviewRecordService();
    final consentAt = DateTime.utc(2026, 11, 3, 5, 20);
    await uploadPreview(tester, records, 'synthetic.txt');
    await tester.pumpWidget(
      ReplicaApp(
        authService: auth,
        personaServiceFactory: () => FakePersonaService(
          personas: const [Persona(id: 'p1', name: '엄마')],
        ),
        recordServiceFactory: (id) =>
            id == 'p1' ? records : PreviewRecordService(),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(NavigationDestination, '기록'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(NavigationDestination, '설정'));
    await tester.pumpAndSettle();
    await openMenu(tester, '기록 사용 동의 내역');
    expect(find.text('synthetic.txt'), findsOneWidget);
    expect(find.text(consentLine(consentAt)), findsOneWidget);
    expect(find.text('동의 정보 미제공'), findsNothing);
  });

  testWidgets(
    'a late answer for the previous account never shows after switching',
    (tester) async {
      final auth = PreviewAuthService();
      addTearDown(auth.dispose);
      final [first, second] = PreviewAuthService.emails;
      await auth.signIn(first, PreviewAuthService.password);
      final byAccount = {first: _HeldRecords(), second: _HeldRecords()};
      await uploadPreview(tester, byAccount[first]!, 'first-account.txt');
      await tester.pumpWidget(
        ReplicaApp(
          authService: auth,
          personaServiceFactory: () => FakePersonaService(
            personas: const [Persona(id: 'p1', name: '엄마')],
          ),
          recordServiceFactory: (id) => id == 'p1'
              ? byAccount[auth.identity!.email]!
              : PreviewRecordService(),
        ),
      );
      await tester.pumpAndSettle();
      // The records tab creates the partner's records; then SC-12.
      Future<void> goToSettings() async {
        await tester.tap(find.widgetWithText(NavigationDestination, '기록'));
        await tester.pumpAndSettle();
        await tester.tap(find.widgetWithText(NavigationDestination, '설정'));
        await tester.pumpAndSettle();
      }

      await goToSettings();
      // The first account's list is held while its sheet is open.
      final gate = byAccount[first]!.gate = Completer<void>();
      await tester.tap(find.text('기록 사용 동의 내역'));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(find.text('동의 내역을 불러오는 중이에요'), findsOneWidget);

      await auth.signIn(second, PreviewAuthService.password);
      await tester.pumpAndSettle();
      gate.complete();
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(find.text('first-account.txt'), findsNothing);
      expect(find.text('동의 내역을 불러오는 중이에요'), findsNothing);

      await goToSettings();
      await openMenu(tester, '기록 사용 동의 내역');
      expect(find.text('아직 올린 기록이 없어요'), findsOneWidget);
      expect(find.text('first-account.txt'), findsNothing);
    },
  );

  group('defaultConsentHistory', () {
    test('a preview login asks no server', () async {
      final auth = PreviewAuthService();
      addTearDown(auth.dispose);
      await auth.signIn(
        PreviewAuthService.emails.first,
        PreviewAuthService.password,
      );
      var clients = 0;
      final service = defaultConsentHistory(
        auth: auth,
        client: () {
          clients++;
          return MockClient((_) async => jsonResponse({}));
        },
        baseUrl: () => Uri.parse('https://api.example.test/'),
      );
      expect(service, isNull);
      expect(clients, 0);
    });

    test('a real login lists the whole account from the backend', () async {
      final auth = _RealLoginAuth();
      addTearDown(auth.dispose);
      await auth.signIn(
        PreviewAuthService.emails.first,
        PreviewAuthService.password,
      );
      final requests = <http.Request>[];
      final client = MockClient((request) async {
        requests.add(request);
        return jsonResponse({
          'items': [recordJson('a')],
          'limit': 50,
          'offset': 0,
        });
      });
      addTearDown(client.close);
      final service = defaultConsentHistory(
        auth: auth,
        client: () => client,
        baseUrl: () => Uri.parse('https://api.example.test/'),
      );
      expect(service, isA<ApiConsentHistoryService>());
      final page = await service!.page(offset: 0);
      expect(
        requests.single.url.toString(),
        'https://api.example.test/records?limit=50&offset=0',
      );
      expect(
        requests.single.headers['Authorization'],
        'Bearer synthetic-token',
      );
      expect(page.items.single.name, 'a.txt');
      expect(page.nextOffset, isNull);
    });

    test('an answer that comes after an account change is refused', () async {
      final auth = _RealLoginAuth();
      addTearDown(auth.dispose);
      final [first, second] = PreviewAuthService.emails;
      await auth.signIn(first, PreviewAuthService.password);
      final answer = Completer<http.Response>();
      final client = MockClient((_) => answer.future);
      addTearDown(client.close);
      final service = defaultConsentHistory(
        auth: auth,
        client: () => client,
        baseUrl: () => Uri.parse('https://api.example.test/'),
      )!;
      final page = service.page(offset: 0);
      await Future<void>.delayed(Duration.zero);
      await auth.signIn(second, PreviewAuthService.password);
      answer.complete(
        jsonResponse({
          'items': [recordJson('first-account')],
          'limit': 50,
          'offset': 0,
        }),
      );
      await expectLater(
        page,
        throwsA(
          isA<BackendFailure>().having(
            (f) => f.kind,
            'kind',
            BackendFailureKind.staleSession,
          ),
        ),
      );
    });
  });
}
