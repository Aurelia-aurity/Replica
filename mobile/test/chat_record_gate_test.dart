import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/history/history_screen.dart';
import 'package:mobile/home/home_screen.dart';
import 'package:mobile/profile/persona_controller.dart';
import 'package:mobile/records/api_record_service.dart';
import 'package:mobile/records/record_models.dart';
import 'package:mobile/records/record_service.dart';

import 'history_test.dart' show TestHistory, conversation, synthPartner;
import 'persona_test_support.dart';
import 'records_test.dart' show ApiTestAuth, Transfer;

/// Conversations of a signed-in account (not the demo).
class _AccountHistory extends TestHistory {
  @override
  bool get isDemo => false;
}

/// Records whose confirmation check answers with [answer].
class _GateRecords extends PreviewRecordService {
  _GateRecords(this.answer);
  Future<bool> Function() answer;
  int checks = 0;

  @override
  Future<bool> hasConfirmedRecord() {
    checks++;
    return answer();
  }
}

Map<String, Object?> _record(
  String id,
  String kind,
  String status, {
  String reflection = 'none',
}) => {
  'id': id,
  'original_name': 'record-$id.${kind == 'text' ? 'txt' : 'm4a'}',
  'kind': kind,
  'status': status,
  'reflection_status': reflection,
  'created_at': '2026-11-10T00:00:00Z',
};

Map<String, Object?> _version(String recordId, String status) => {
  'id': 'v-$recordId',
  'record_id': recordId,
  'revision': 1,
  'content': 'synthetic text',
  'status': status,
  'updated_at': '2026-11-10T00:00:00Z',
  'confirmed_at': status == 'confirmed' ? '2026-11-10T00:00:00Z' : null,
};

void main() {
  group('ApiRecordService.hasConfirmedRecord', () {
    late List<String> lookedUp;

    Future<ApiRecordService> api(
      List<Map<String, Object?>> records, {
      Map<String, Object> versions = const {},
      bool failList = false,
    }) async {
      final auth = ApiTestAuth();
      addTearDown(auth.dispose);
      await auth.signIn('preview.a@example.com', 'Replica123!');
      lookedUp = [];
      final client = MockClient((request) async {
        if (request.url.path == '/records') {
          if (failList) return http.Response('{}', 500);
          return http.Response(jsonEncode({'items': records}), 200);
        }
        final id = request.url.pathSegments[1];
        lookedUp.add(id);
        final version = versions[id];
        if (version is int) return http.Response('{}', version);
        return http.Response(
          jsonEncode({
            'items': [?version],
          }),
          200,
        );
      });
      addTearDown(client.close);
      return ApiRecordService(
        client: client,
        baseUrl: Uri.parse('https://example.invalid'),
        auth: auth,
        personaId: 'persona',
        fileTransport: Transfer(),
        policy: const RecordPolicy(maxBytes: 1000, consentVersion: 'test'),
      );
    }

    test(
      'a record being reflected counts as confirmed, without a lookup',
      () async {
        // Confirmed is enough for a new conversation: `pending` and `failed`
        // count as much as `reflected` (#137).
        for (final reflection in ['pending', 'reflected', 'failed']) {
          final service = await api([
            _record('t', 'text', 'ready', reflection: reflection),
          ]);
          expect(
            await service.hasConfirmedRecord(),
            isTrue,
            reason: reflection,
          );
          expect(lookedUp, isEmpty);
        }
      },
    );

    test('a ready record without a reflection status is looked up', () async {
      final service = await api(
        [_record('t', 'text', 'ready')],
        versions: {'t': _version('t', 'confirmed')},
      );
      expect(await service.hasConfirmedRecord(), isTrue);
      expect(lookedUp, ['t']);
    });

    test('an audio record counts once its transcript is confirmed', () async {
      final records = [_record('a', 'audio', 'ready')];
      expect(
        await (await api(
          records,
          versions: {'a': _version('a', 'confirmed')},
        )).hasConfirmedRecord(),
        isTrue,
      );
      expect(
        await (await api(
          records,
          versions: {'a': _version('a', 'draft')},
        )).hasConfirmedRecord(),
        isFalse,
      );
    });

    test('records that are not confirmed are no records', () async {
      final service = await api([
        _record('f', 'audio', 'failed'),
        _record('p', 'audio', 'processing'),
        _record('u', 'text', 'uploading'),
        // Still being processed: it can still fail.
        _record('s', 'text', 'uploaded'),
        _record('d', 'text', 'deleting'),
      ]);
      expect(await service.hasConfirmedRecord(), isFalse);
    });

    test('an unchecked confirmation is not taken for no records', () async {
      final service = await api(
        [_record('a', 'audio', 'ready')],
        versions: {'a': 500},
      );
      // The list still shows the record, as "확인 필요".
      expect((await service.list()).single.statusLabel, '확인 필요');
      await expectLater(
        service.hasConfirmedRecord(),
        throwsA(isA<RecordCheckIncomplete>()),
      );
    });

    test('another confirmed record settles an unchecked one', () async {
      final service = await api(
        [
          _record('a', 'audio', 'ready'),
          _record('t', 'text', 'ready', reflection: 'pending'),
        ],
        versions: {'a': 500},
      );
      expect(await service.hasConfirmedRecord(), isTrue);
    });

    test('stops looking up once a record is confirmed', () async {
      final text = await api([
        _record('a', 'audio', 'ready'),
        _record('t', 'text', 'ready', reflection: 'pending'),
      ]);
      expect(await text.hasConfirmedRecord(), isTrue);
      expect(lookedUp, isEmpty);

      final audio = await api(
        [for (var i = 0; i < 9; i++) _record('a$i', 'audio', 'ready')],
        versions: {'a1': _version('a1', 'confirmed')},
      );
      expect(await audio.hasConfirmedRecord(), isTrue);
      // Only the first group of four.
      expect(lookedUp, ['a0', 'a1', 'a2', 'a3']);
    });

    test('a failed list is not taken for no records', () async {
      final service = await api([], failList: true);
      await expectLater(service.hasConfirmedRecord(), throwsA(anything));
    });
  });

  group('new conversation without a confirmed record', () {
    late PersonaController personas;

    Future<void> pumpHome(
      WidgetTester tester,
      TestHistory history,
      _GateRecords records,
    ) async {
      personas = PersonaController(
        FakePersonaService(personas: [synthPartner]),
      );
      addTearDown(personas.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: HomeScreen(
            history: history,
            personas: personas,
            recordServiceFor: (_) => records,
          ),
        ),
      );
      await tester.pumpAndSettle();
    }

    int selectedTab(WidgetTester tester) =>
        tester.widget<NavigationBar>(find.byType(NavigationBar)).selectedIndex;

    Future<void> openHistoryTab(WidgetTester tester) async {
      await tester.tap(find.text('대화').last);
      await tester.pumpAndSettle();
      expect(selectedTab(tester), 2);
    }

    testWidgets('home card: 확인 opens the records tab', (tester) async {
      final history = _AccountHistory();
      final records = _GateRecords(() async => false);
      await pumpHome(tester, history, records);
      await tester.tap(find.text('텍스트로 대화'));
      await tester.pumpAndSettle();
      expect(find.text(noConfirmedRecordNotice), findsOneWidget);
      expect(find.byType(Checkbox), findsNothing);
      await tester.tap(find.text('확인'));
      await tester.pumpAndSettle();
      expect(find.text(noConfirmedRecordNotice), findsNothing);
      expect(selectedTab(tester), 1);
      expect(history.creates, 0);
    });

    testWidgets('home card: 취소 stays home', (tester) async {
      final history = _AccountHistory();
      await pumpHome(tester, history, _GateRecords(() async => false));
      await tester.tap(find.text('텍스트로 대화'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('취소'));
      await tester.pumpAndSettle();
      expect(find.text(noConfirmedRecordNotice), findsNothing);
      expect(find.byType(Checkbox), findsNothing);
      expect(selectedTab(tester), 0);
      expect(history.creates, 0);
    });

    testWidgets('history tab: 확인 opens the records tab, 취소 goes home', (
      tester,
    ) async {
      final history = _AccountHistory();
      await pumpHome(tester, history, _GateRecords(() async => false));
      await openHistoryTab(tester);
      await tester.tap(find.text('새 대화').first);
      await tester.pumpAndSettle();
      // Asked before the mode sheet.
      expect(find.text(noConfirmedRecordNotice), findsOneWidget);
      expect(find.text('어떤 방식으로 대화할까요?'), findsNothing);
      await tester.tap(find.text('확인'));
      await tester.pumpAndSettle();
      expect(selectedTab(tester), 1);

      await openHistoryTab(tester);
      await tester.tap(find.text('새 대화').first);
      await tester.pumpAndSettle();
      await tester.tap(find.text('취소'));
      await tester.pumpAndSettle();
      expect(selectedTab(tester), 0);
      expect(history.creates, 0);
    });

    testWidgets('a failed check offers a retry instead of the notice', (
      tester,
    ) async {
      final history = _AccountHistory();
      final records = _GateRecords(
        () async => throw const RecordCheckIncomplete(),
      );
      await pumpHome(tester, history, records);
      await tester.tap(find.text('텍스트로 대화'));
      await tester.pumpAndSettle();
      expect(find.text(recordCheckFailedNotice), findsOneWidget);
      expect(find.text(noConfirmedRecordNotice), findsNothing);
      expect(find.byType(Checkbox), findsNothing);

      records.answer = () async => true;
      await tester.tap(find.text('다시 시도'));
      await tester.pumpAndSettle();
      expect(records.checks, 2);
      expect(find.byType(Checkbox), findsOneWidget);
    });

    testWidgets('history tab: a failed check offers a retry', (tester) async {
      final history = _AccountHistory();
      final records = _GateRecords(() async => throw StateError('offline'));
      await pumpHome(tester, history, records);
      await openHistoryTab(tester);
      await tester.tap(find.text('새 대화').first);
      await tester.pumpAndSettle();
      expect(find.text(recordCheckFailedNotice), findsOneWidget);
      expect(find.text('어떤 방식으로 대화할까요?'), findsNothing);
      expect(selectedTab(tester), 2);

      records.answer = () async => true;
      await tester.tap(find.text('다시 시도'));
      await tester.pumpAndSettle();
      expect(find.text('어떤 방식으로 대화할까요?'), findsOneWidget);
    });

    testWidgets('the retry notice closes when its tab is left', (tester) async {
      final history = _AccountHistory();
      final records = _GateRecords(() async => throw StateError('offline'));
      await pumpHome(tester, history, records);

      // History tab: leaving it removes the retry of a screen that is gone.
      await openHistoryTab(tester);
      await tester.tap(find.text('새 대화').first);
      await tester.pumpAndSettle();
      expect(find.text(recordCheckFailedNotice), findsOneWidget);
      await tester.tap(find.text('홈').last);
      await tester.pumpAndSettle();
      expect(find.text(recordCheckFailedNotice), findsNothing);
      expect(tester.takeException(), isNull);

      // Home card: likewise once the records tab is opened.
      await tester.tap(find.text('텍스트로 대화'));
      await tester.pumpAndSettle();
      expect(find.text(recordCheckFailedNotice), findsOneWidget);
      await tester.tap(find.text('기록').last);
      await tester.pumpAndSettle();
      expect(find.text(recordCheckFailedNotice), findsNothing);
      expect(records.checks, 2);
      expect(history.creates, 0);
    });

    testWidgets('a conversation retry after leaving the history tab is safe', (
      tester,
    ) async {
      final history = _AccountHistory()
        ..items = [conversation()]
        ..failGet = true;
      await pumpHome(tester, history, _GateRecords(() async => true));
      await openHistoryTab(tester);
      await tester.tap(find.text(conversation().firstQuestion).first);
      await tester.pumpAndSettle();
      expect(find.text('대화를 불러오지 못했어요.'), findsOneWidget);
      await tester.tap(find.text('홈').last);
      await tester.pumpAndSettle();
      // This notice stays across tabs; its retry must not reach the
      // history screen that is gone.
      expect(find.text('다시 시도'), findsOneWidget);
      await tester.tap(find.text('다시 시도'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });

    testWidgets('a confirmed record starts as before', (tester) async {
      final history = _AccountHistory();
      final records = _GateRecords(() async => true);
      await pumpHome(tester, history, records);
      await tester.tap(find.text('텍스트로 대화'));
      await tester.pumpAndSettle();
      expect(find.text(noConfirmedRecordNotice), findsNothing);
      await tester.tap(find.byType(Checkbox));
      await tester.pumpAndSettle();
      await tester.tap(find.text('대화 시작'));
      await tester.pumpAndSettle();
      expect(records.checks, 1);
      expect(history.creates, 1);
    });

    testWidgets('the demo is not checked', (tester) async {
      final history = TestHistory();
      final records = _GateRecords(() async => false);
      await pumpHome(tester, history, records);
      await tester.tap(find.text('텍스트로 대화'));
      await tester.pumpAndSettle();
      expect(find.text(noConfirmedRecordNotice), findsNothing);
      expect(find.byType(Checkbox), findsOneWidget);
      expect(records.checks, 0);
    });

    testWidgets('an existing conversation still opens', (tester) async {
      final history = _AccountHistory()..items = [conversation()];
      final records = _GateRecords(() async => false);
      await pumpHome(tester, history, records);
      await openHistoryTab(tester);
      await tester.tap(find.text(conversation().firstQuestion).first);
      await tester.pumpAndSettle();
      expect(find.text(noConfirmedRecordNotice), findsNothing);
      expect(find.byTooltip('메시지 전송'), findsOneWidget);
      expect(records.checks, 0);
    });
  });
}
