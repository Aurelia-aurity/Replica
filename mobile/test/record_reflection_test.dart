import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/auth/preview_auth_service.dart';
import 'package:mobile/profile/style_profile_models.dart';
import 'package:mobile/records/api_record_service.dart';
import 'package:mobile/records/record_controller.dart';
import 'package:mobile/records/record_models.dart';
import 'package:mobile/records/record_review.dart';
import 'package:mobile/records/record_review_screen.dart';
import 'package:mobile/records/record_service.dart';
import 'package:mobile/services/backend_service.dart';

import 'records_test.dart' show ApiTestAuth, Transfer;

/// One confirmed record whose reflection the server reports, and scripted
/// answers to reflection requests. Fixtures never contain user contents.
class _Reflecting extends PreviewRecordService {
  _Reflecting({this.enabled = true});
  final bool enabled;
  var reflection = ReflectionStatus.failed;
  final operations = <String>[];

  /// Each request takes the next answer: an [AnalysisStatus] or a failure to
  /// throw.
  final answers = <Object>[];

  RecordEntry get entry => RecordEntry(
    id: 'record',
    name: '합성 기록.txt',
    kind: RecordKind.text,
    status: RecordStatus.ready,
    createdAt: DateTime.utc(2026, 12, 1),
    textConfirmed: true,
    reflection: reflection,
  );

  @override
  Future<List<RecordEntry>> list() async => [entry];

  @override
  Future<RecordReview> review(String recordId) async => RecordReview(
    record: entry,
    version: TextVersion(
      id: 'version',
      recordId: 'record',
      revision: 1,
      content: '합성 본문입니다.',
      status: 'confirmed',
      updatedAt: DateTime.utc(2026, 12, 1),
      confirmedAt: DateTime.utc(2026, 12, 1),
    ),
  );

  @override
  bool get canRequestReflection => enabled;

  @override
  Future<AnalysisStatus> requestReflection({
    required String operationId,
  }) async {
    operations.add(operationId);
    final answer = answers.removeAt(0);
    if (answer is BackendFailure) throw answer;
    if (answer == AnalysisStatus.running) {
      reflection = ReflectionStatus.pending;
    }
    return answer as AnalysisStatus;
  }
}

const _network = BackendFailure(BackendFailureKind.network, retryable: true);

void main() {
  group('RecordController.requestReflection', () {
    late _Reflecting service;
    late RecordController records;
    setUp(() async {
      service = _Reflecting();
      records = RecordController(service);
      await records.refresh();
    });
    tearDown(() => records.dispose());

    test('a new job moves the record back to reflecting', () async {
      expect(records.entries.single.statusLabel, '반영 실패');
      service.answers.add(AnalysisStatus.running);
      final message = await records.requestReflection();
      expect(message, contains('다시 진행하고 있어요'));
      expect(records.requestingReflection, isFalse);
      // The list was read again: the record is checked until it is reflected.
      expect(records.entries.single.statusLabel, '반영 중');
      expect(records.entries.single.inProgress, isTrue);
    });

    test('a lost answer is retried with the same operation id', () async {
      service.answers.addAll([_network, AnalysisStatus.running]);
      expect(await records.requestReflection(), contains('네트워크'));
      await records.requestReflection();
      expect(service.operations, hasLength(2));
      expect(service.operations.first, service.operations.last);
      // The next request after an answer is a new one.
      service.answers.add(AnalysisStatus.succeeded);
      // No new job after a succeeded analysis: say why the record stays.
      expect(await records.requestReflection(), contains('다시 요청해도 바뀌지 않아요'));
      expect(service.operations.last, isNot(service.operations.first));
    });

    test('an answered failure does not reuse its operation id', () async {
      service.answers.addAll([
        const BackendFailure(
          BackendFailureKind.generic,
          code: 'ANALYSIS_UNAVAILABLE',
        ),
        const BackendFailure(BackendFailureKind.generic, code: 'INVALID_INPUT'),
        AnalysisStatus.unknown,
      ]);
      expect(await records.requestReflection(), '지금은 반영을 다시 요청할 수 없어요.');
      expect(await records.requestReflection(), contains('확정된 기록이 없어'));
      expect(await records.requestReflection(), contains('아직 확인하고 있어요'));
      expect(service.operations.toSet(), hasLength(3));
      expect(records.entries.single.statusLabel, '반영 실패');
    });

    test('a service without the request sends nothing', () async {
      final preview = _Reflecting(enabled: false);
      final other = RecordController(preview);
      addTearDown(other.dispose);
      expect(await other.requestReflection(), contains('요청할 수 없어요'));
      expect(preview.operations, isEmpty);
    });
  });

  group('record detail', () {
    Future<_Reflecting> pump(WidgetTester tester, _Reflecting service) async {
      final records = RecordController(service);
      addTearDown(records.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: RecordReviewScreen(
            key: ObjectKey(service),
            records: records,
            entry: service.entry,
          ),
        ),
      );
      await tester.pumpAndSettle();
      return service;
    }

    testWidgets('a failed reflection can be requested again', (tester) async {
      final service = await pump(tester, _Reflecting());
      expect(find.text('기록 상세'), findsOneWidget);
      expect(find.textContaining('상태    반영 실패'), findsOneWidget);
      expect(find.textContaining('확정 기록 전체로 분석을 다시 시도해요'), findsOneWidget);
      service.answers.add(AnalysisStatus.running);
      final request = find.byKey(const ValueKey('reflection-request'));
      await tester.ensureVisible(request);
      await tester.pumpAndSettle();
      await tester.tap(request);
      await tester.pumpAndSettle();
      expect(find.textContaining('다시 진행하고 있어요'), findsOneWidget);
      expect(service.operations, hasLength(1));
      // Read again: being reflected, so the button is gone.
      expect(find.textContaining('상태    반영 중'), findsOneWidget);
      expect(find.byKey(const ValueKey('reflection-request')), findsNothing);
      // Leaving stops the quiet checks.
      await tester.pumpWidget(const SizedBox());
    });

    testWidgets('only a failed reflection offers the request', (tester) async {
      await pump(
        tester,
        _Reflecting()..reflection = ReflectionStatus.reflected,
      );
      expect(find.textContaining('상태    반영됨'), findsOneWidget);
      expect(find.byKey(const ValueKey('reflection-request')), findsNothing);
      await pump(tester, _Reflecting(enabled: false));
      expect(find.textContaining('상태    반영 실패'), findsOneWidget);
      expect(find.byKey(const ValueKey('reflection-request')), findsNothing);
    });
  });

  test('the API asks for the analysis again with the operation id', () async {
    final auth = ApiTestAuth();
    addTearDown(auth.dispose);
    await auth.signIn('preview.a@example.com', PreviewAuthService.password);
    final seen = <http.Request>[];
    final client = MockClient((request) async {
      seen.add(request);
      return http.Response(
        jsonEncode({
          'operation_id': 'op-1',
          'status': 'running',
          'started_at': '2026-12-01T00:00:00Z',
          'updated_at': '2026-12-01T00:00:00Z',
        }),
        202,
        headers: {'content-type': 'application/json'},
      );
    });
    addTearDown(client.close);
    final RecordService api = ApiRecordService(
      client: client,
      baseUrl: Uri.parse('https://api.invalid'),
      auth: auth,
      personaId: 'persona',
      policy: const RecordPolicy(maxBytes: 1000, consentVersion: 'test'),
      fileTransport: Transfer(),
    );
    expect(api.canRequestReflection, isTrue);
    expect(
      await api.requestReflection(operationId: 'op-1'),
      AnalysisStatus.running,
    );
    expect(seen.single.method, 'POST');
    expect(seen.single.url.path, '/personas/persona/style-profile/analysis');
    expect(jsonDecode(seen.single.body), {'operation_id': 'op-1'});
  });
}
