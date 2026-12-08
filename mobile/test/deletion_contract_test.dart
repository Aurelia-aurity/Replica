import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/auth/auth_gate.dart';
import 'package:mobile/auth/preview_auth_service.dart';
import 'package:mobile/main.dart';
import 'package:mobile/records/api_record_service.dart';
import 'package:mobile/records/deletion_sheet.dart';
import 'package:mobile/records/record_controller.dart';
import 'package:mobile/records/record_deletion.dart';
import 'package:mobile/records/record_models.dart';
import 'package:mobile/records/record_service.dart';
import 'package:mobile/services/backend_service.dart';

import 'record_deletion_test.dart'
    show DeletionFixture, openAccountDeletion, withPartner;
import 'records_test.dart' show ApiTestAuth, Transfer;

/// The deletion job object of the app-backend contract (#123, #132).
Map<String, Object?> jobJson({
  String id = 'job',
  String type = 'record',
  String target = 'record',
  String status = 'pending',
  List<String> remaining = const ['storage', 'database'],
  int attempts = 0,
  String? error,
  String? nextAttemptAt,
  String? parent,
}) => {
  'id': id,
  'target_type': type,
  'target_id': target,
  'status': status,
  'remaining_steps': remaining,
  'attempt_count': attempts,
  'last_error_code': error,
  'next_attempt_at': nextAttemptAt,
  'parent_job_id': parent,
  'created_at': '2026-12-04T00:00:00Z',
  'updated_at': '2026-12-04T00:00:00Z',
  'finished_at': status == 'completed' ? '2026-12-04T00:01:00Z' : null,
};

http.Response errorResponse(int status, String code) => http.Response(
  jsonEncode({
    'error': {'code': code, 'message': 'synthetic', 'retryable': false},
  }),
  status,
);

/// A real (not preview) login that never touches the network.
class _RealAuth extends ApiTestAuth {
  @override
  bool get isPreview => false;
}

ApiRecordService api(
  http.Client client,
  ApiTestAuth auth, {
  String? personaId = 'persona',
}) => ApiRecordService(
  client: client,
  baseUrl: Uri.parse('https://example.invalid'),
  auth: auth,
  personaId: personaId,
  policy: const RecordPolicy(maxBytes: 1000, consentVersion: 'test'),
  fileTransport: Transfer(),
);

/// Answers deletion requests with whatever the test queues.
class _Queued extends PreviewRecordService {
  final answers = <FutureOr<DeletionJob> Function()>[];
  final calls = <String>[];
  @override
  bool get isPreview => false;
  FutureOr<DeletionJob> _next(String call) {
    calls.add(call);
    return answers.removeAt(0)();
  }

  @override
  Future<DeletionJob> deleteRecord(String recordId) async =>
      _next('delete $recordId');
  @override
  Future<DeletionJob> deleteAccount() async => _next('delete account');
  @override
  Future<DeletionJob> deletionJob(String jobId) async => _next('get $jobId');
  @override
  Future<DeletionJob> retryDeletion(DeletionJob job) async =>
      _next('retry ${job.id}');
}

DeletionJob job({
  String type = 'record',
  String target = 'record',
  String status = 'pending',
  List<String> remaining = const ['storage', 'database'],
  int attempts = 0,
  String? error,
  DateTime? next,
  String? parent,
}) => DeletionJob.fromJson(
  jobJson(
    type: type,
    target: target,
    status: status,
    remaining: remaining,
    attempts: attempts,
    error: error,
    nextAttemptAt: next?.toIso8601String(),
    parent: parent,
  ),
);

/// The account deletion that took a record job over.
DeletionJob accountJob({
  String status = 'running',
  List<String> remaining = const ['storage', 'database', 'auth'],
  String? error,
}) => DeletionJob.fromJson(
  jobJson(
    id: 'account-job',
    type: 'account',
    target: 'user',
    status: status,
    remaining: remaining,
    error: error,
  ),
);

/// A record job the account deletion took over after it partly failed.
DeletionJob absorbedJob({String parent = 'account-job'}) =>
    job(status: 'failed', error: 'storage_error', parent: parent);

Future<void> showSheet(
  WidgetTester tester,
  RecordDeletionController controller,
) async {
  await tester.pumpWidget(
    MaterialApp(
      home: Scaffold(body: DeletionSheet(controller: controller)),
    ),
  );
  await tester.pumpAndSettle();
}

String? confirmLabel(WidgetTester tester) =>
    (tester
                .widget<FilledButton>(
                  find.byKey(const ValueKey('delete-confirm')),
                )
                .child!
            as Text)
        .data;

void main() {
  group('deletion job state', () {
    final later = DateTime.utc(2026, 12, 4, 2);

    test('reads next_attempt_at and parent_job_id', () {
      final parsed = job(next: later, parent: 'account-job');
      expect(parsed.nextAttemptAt, later);
      expect(parsed.parentJobId, 'account-job');
      final plain = DeletionJob.fromJson(
        jobJson()
          ..remove('next_attempt_at')
          ..remove('parent_job_id'),
      );
      expect(plain.nextAttemptAt, isNull);
      expect(plain.parentJobId, isNull);
    });

    test('a scheduled final check without an error is finishing', () {
      final finishing = job(next: later);
      expect(finishing.finishing, isTrue);
      expect(finishing.retryingAutomatically, isFalse);
      expect(finishing.failed, isFalse);
      expect(finishing.running, isTrue);
      expect(finishing.statusLabel(), '삭제를 마무리하는 중');

      final retrying = job(next: later, error: 'storage_unavailable');
      expect(retrying.finishing, isFalse);
      expect(retrying.retryingAutomatically, isTrue);
      expect(retrying.failed, isFalse);

      // Pending without a time is accepted and waiting to be picked up.
      expect(job().finishing, isFalse);
      expect(job().retryingAutomatically, isFalse);
      // Only `pending` waits; other states never show these.
      expect(job(status: 'running', next: later).finishing, isFalse);
    });

    test('a job taken over by another never shows its own failure', () {
      final absorbed = job(
        status: 'failed',
        error: 'storage_error',
        parent: 'account-job',
      );
      expect(absorbed.absorbed, isTrue);
      expect(absorbed.failed, isFalse);
      expect(absorbed.statusLabel(parentType: 'account'), '계정 삭제에 포함됨');
      expect(absorbed.statusLabel(parentType: 'persona'), '대화 상대 삭제에 포함됨');
      expect(absorbed.statusLabel(), '다른 삭제 요청에 포함됨');
      // What the job that took it over is doing shows only as that job's.
      expect(
        absorbed.statusLabel(
          parentType: 'account',
          parent: accountJob(status: 'failed', error: 'storage_error'),
        ),
        '계정 삭제에 포함됨 · 일부 삭제 실패',
      );
      expect(
        absorbed.statusLabel(parentType: 'account', parent: accountJob()),
        '계정 삭제에 포함됨',
      );
      // Closed together with its parent: complete like any other job.
      final closed = job(status: 'completed', remaining: [], parent: 'p');
      expect(closed.absorbed, isFalse);
      expect(closed.complete, isTrue);
    });
  });

  group('contract requests', () {
    test('retry posts to the same job and accepts it back pending', () async {
      final auth = ApiTestAuth();
      addTearDown(auth.dispose);
      await auth.signIn('preview.a@example.com', PreviewAuthService.password);
      final seen = <String>[];
      final client = MockClient((request) async {
        seen.add('${request.method} ${request.url.path}');
        expect(request.headers['Authorization'], 'Bearer synthetic-test-token');
        expect(request.body, isEmpty);
        return http.Response(
          jsonEncode(jobJson(status: 'pending', attempts: 3)),
          202,
        );
      });
      addTearDown(client.close);
      final service = api(client, auth);
      expect(service.canRetryDeletion, isTrue);
      final retried = await service.retryDeletion(
        job(status: 'failed', attempts: 3, error: 'storage_error'),
      );
      expect(seen, ['POST /deletion-jobs/job/retry']);
      expect(retried.id, 'job');
      expect(retried.status, 'pending');
      expect(retried.nextAttemptAt, isNull);
    });

    test('account deletion is DELETE /account without a body', () async {
      final auth = ApiTestAuth();
      addTearDown(auth.dispose);
      await auth.signIn('preview.a@example.com', PreviewAuthService.password);
      final seen = <String>[];
      final client = MockClient((request) async {
        seen.add('${request.method} ${request.url.path}');
        expect(request.headers['Authorization'], 'Bearer synthetic-test-token');
        expect(request.body, isEmpty);
        return http.Response(
          jsonEncode(
            jobJson(
              type: 'account',
              target: 'user',
              remaining: ['storage', 'database', 'auth'],
            ),
          ),
          202,
        );
      });
      addTearDown(client.close);
      // The account scope has no partner.
      final service = api(client, auth, personaId: null);
      expect(service.canDeleteAccount, isTrue);
      final requested = await service.deleteAccount();
      expect(seen, ['DELETE /account']);
      expect(requested.targetType, 'account');
      expect(requested.complete, isFalse);
      // Without a partner there are no records to list or upload to.
      expect(service.list, throwsStateError);
    });

    test('a real login gets the backend for the account scope too', () {
      final auth = _RealAuth();
      addTearDown(auth.dispose);
      final client = MockClient((_) async => http.Response('{}', 500));
      addTearDown(client.close);
      final service = defaultRecordService(
        auth: auth,
        personaId: null,
        client: () => client,
        baseUrl: () => Uri.parse('https://example.invalid'),
      );
      expect(service, isA<ApiRecordService>());
      expect(service.isPreview, isFalse);
      expect(service.canDeleteAccount, isTrue);
      final preview = PreviewAuthService();
      addTearDown(preview.dispose);
      expect(
        defaultRecordService(
          auth: preview,
          personaId: null,
          client: () => client,
          baseUrl: () => Uri.parse('https://example.invalid'),
        ),
        isA<PreviewRecordService>(),
      );
    });
  });

  group('account deletion answers', () {
    test('401 codes are told apart from an expired session', () {
      final deleted = BackendFailure.fromResponse(
        statusCode: 401,
        body: {
          'error': {'code': 'ACCOUNT_DELETED'},
        },
      );
      expect(deleted.code, accountDeletedCode);
      expect(deleted.kind, BackendFailureKind.unauthenticated);
      final incomplete = BackendFailure.fromResponse(
        statusCode: 401,
        body: {
          'error': {'code': 'ACCOUNT_DELETION_INCOMPLETE'},
        },
      );
      expect(incomplete.code, accountDeletionIncompleteCode);
      expect(incomplete.kind, BackendFailureKind.generic);
      expect(incomplete.canRetry, isTrue);
      expect(
        BackendFailure.fromResponse(statusCode: 401, body: null).code,
        'UNAUTHENTICATED',
      );
      expect(
        BackendFailure.fromResponse(
          statusCode: 409,
          body: {
            'error': {'code': 'ACCOUNT_DELETING'},
          },
        ).userMessage,
        contains('계정 삭제가 진행 중'),
      );
    });

    Future<void> answer(
      ApiTestAuth auth,
      http.Response Function() response,
    ) async {
      final client = MockClient((_) async => response());
      addTearDown(client.close);
      try {
        await api(client, auth, personaId: null).deletionJob('job');
      } on BackendFailure {
        /* Expected. */
      }
      await Future<void>.delayed(Duration.zero);
    }

    test('ACCOUNT_DELETED ends the session as a deleted account', () async {
      final auth = ApiTestAuth();
      addTearDown(auth.dispose);
      await auth.signIn('preview.a@example.com', PreviewAuthService.password);
      await answer(auth, () => errorResponse(401, 'ACCOUNT_DELETED'));
      expect(auth.identity, isNull);
      expect(auth.notice, contains('계정 삭제를 완료했어요'));
    });

    testWidgets('ACCOUNT_DELETED while the sheet is open ends the session', (
      tester,
    ) async {
      final auth = PreviewAuthService();
      addTearDown(auth.dispose);
      await auth.signIn('preview.a@example.com', PreviewAuthService.password);
      final service = _DeletedOnCheck();
      await tester.pumpWidget(
        ReplicaApp(
          authService: auth,
          personaServiceFactory: withPartner,
          recordServiceFactory: (_) => service,
        ),
      );
      await tester.pumpAndSettle();
      await openAccountDeletion(tester);
      await tester.tap(find.byKey(const ValueKey('account-delete-understood')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('delete-confirm')));
      await tester.pumpAndSettle();
      expect(find.text('삭제가 진행 중이에요. 아직 완료되지 않았어요.'), findsOneWidget);
      // Checking again: the login is gone and the job completed.
      await tester.tap(find.byKey(const ValueKey('delete-confirm')));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(auth.identity, isNull);
      expect(auth.notice, contains('계정 삭제를 완료했어요'));
      expect(find.byType(DeletionSheet), findsNothing);
      expect(find.byKey(const ValueKey('auth-email')), findsOneWidget);
    });

    test('ACCOUNT_DELETION_INCOMPLETE keeps the session', () async {
      final auth = ApiTestAuth();
      addTearDown(auth.dispose);
      await auth.signIn('preview.a@example.com', PreviewAuthService.password);
      await answer(
        auth,
        () => errorResponse(401, 'ACCOUNT_DELETION_INCOMPLETE'),
      );
      expect(auth.identity, isNotNull);
      expect(auth.notice, isNull);
    });

    test('a plain 401 is still an expired session', () async {
      final auth = ApiTestAuth();
      addTearDown(auth.dispose);
      await auth.signIn('preview.a@example.com', PreviewAuthService.password);
      await answer(auth, () => errorResponse(401, 'UNAUTHENTICATED'));
      expect(auth.identity, isNull);
      expect(auth.notice, isNot(contains('계정 삭제')));
    });

    test('incomplete is checked again until the deletion completes', () async {
      final service = _Queued()
        ..answers.addAll([
          () => job(type: 'account', target: 'user', remaining: ['auth']),
          () => throw const BackendFailure(
            BackendFailureKind.generic,
            code: accountDeletionIncompleteCode,
            retryable: true,
          ),
          () => throw const BackendFailure(
            BackendFailureKind.unauthenticated,
            code: accountDeletedCode,
          ),
        ]);
      final c = RecordDeletionController(
        service: service,
        targetId: '#account',
        account: true,
      );
      addTearDown(c.dispose);
      expect(await c.execute(), isFalse);
      expect(await c.execute(), isFalse);
      expect(c.accountFinishing, isTrue);
      expect(c.complete, isFalse);
      expect(c.inProgress, isTrue);
      expect(c.error, isNull);
      expect(c.statusLabel, '계정 삭제를 마무리하는 중');
      expect(await c.execute(), isTrue);
      expect(c.complete, isTrue);
      expect(c.accountFinishing, isFalse);
      expect(service.calls, ['delete account', 'get job', 'get job']);
    });

    testWidgets('the sheet shows an incomplete account deletion as finishing', (
      tester,
    ) async {
      final service = _Queued()
        ..answers.add(
          () => throw const BackendFailure(
            BackendFailureKind.generic,
            code: accountDeletionIncompleteCode,
            retryable: true,
          ),
        );
      final c = RecordDeletionController(
        service: service,
        targetId: '#account',
        account: true,
      );
      addTearDown(c.dispose);
      await c.execute();
      await showSheet(tester, c);
      expect(find.text('계정 삭제를 마무리하는 중이에요. 아직 완료되지 않았어요.'), findsOneWidget);
      expect(
        find.byKey(const ValueKey('account-delete-understood')),
        findsNothing,
      );
      expect(confirmLabel(tester), '상태 다시 확인');
      expect(find.text('닫기'), findsOneWidget);
    });

    test('a record cannot be deleted alone while the account is', () async {
      final service = _Queued()
        ..answers.add(
          () => throw const BackendFailure(
            BackendFailureKind.generic,
            code: accountDeletingCode,
            statusCode: 409,
          ),
        );
      final c = RecordDeletionController(service: service, targetId: 'record');
      addTearDown(c.dispose);
      expect(await c.execute(), isFalse);
      expect(c.job, isNull);
      expect(c.error, contains('계정 삭제에서 함께 지워져요'));
    });
  });

  group('the same request sent again', () {
    test('a 202 with the open job continues it, unchanged', () async {
      final failed = job(
        status: 'failed',
        attempts: 4,
        error: 'storage_error',
        remaining: ['storage'],
      );
      final service = _Queued()
        ..answers.addAll([
          () => failed,
          () => job(status: 'pending', attempts: 4, remaining: ['storage']),
        ]);
      final c = RecordDeletionController(service: service, targetId: 'record');
      addTearDown(c.dispose);
      expect(await c.execute(), isFalse);
      expect(c.resumed, isTrue);
      expect(c.job!.failed, isTrue);
      // The failed job is restarted only by the retry request.
      await c.execute(retry: true);
      expect(service.calls, ['delete record', 'retry job']);
      expect(c.job!.running, isTrue);
    });

    test('a new job is not reported as continued', () async {
      final service = _Queued()..answers.add(() => job());
      final c = RecordDeletionController(service: service, targetId: 'record');
      addTearDown(c.dispose);
      await c.execute();
      expect(c.resumed, isFalse);
    });

    testWidgets('the sheet says it continues the earlier request', (
      tester,
    ) async {
      final service = _Queued()
        ..answers.add(
          () => job(status: 'running', attempts: 1, remaining: ['database']),
        );
      final c = RecordDeletionController(service: service, targetId: 'record');
      addTearDown(c.dispose);
      await c.execute();
      await showSheet(tester, c);
      expect(
        find.text('이미 접수된 삭제 요청이 있어 그 진행 상황을 이어서 보여 드려요.'),
        findsOneWidget,
      );
      c.stopWatching();
    });
  });

  group('sheet states from the job', () {
    testWidgets('a scheduled final check is shown as finishing, not failed', (
      tester,
    ) async {
      final c = RecordDeletionController(
        service: _Queued(),
        targetId: 'record',
        job: job(remaining: ['storage'], next: DateTime.utc(2026, 12, 4, 2)),
      );
      addTearDown(c.dispose);
      await showSheet(tester, c);
      c.stopWatching();
      expect(find.text('삭제를 마무리하는 중이에요. 아직 완료되지 않았어요.'), findsOneWidget);
      expect(find.textContaining('최대 약 2시간'), findsOneWidget);
      expect(find.text('일부 자료를 삭제하지 못했어요.'), findsNothing);
      expect(confirmLabel(tester), '상태 다시 확인');
    });

    testWidgets('a job taken over by the account hides failure and retry', (
      tester,
    ) async {
      final service = _Queued()..answers.add(accountJob);
      final c = RecordDeletionController(
        service: service,
        targetId: 'record',
        job: absorbedJob(),
      )..parentType = 'account';
      addTearDown(c.dispose);
      await showSheet(tester, c);
      c.stopWatching();
      expect(find.text('계정 삭제에 포함됨 · 함께 처리하고 있어요.'), findsOneWidget);
      expect(find.text('일부 자료를 삭제하지 못했어요.'), findsNothing);
      expect(find.textContaining('오류 코드'), findsNothing);
      expect(find.text('다시 시도'), findsNothing);
      expect(confirmLabel(tester), '상태 다시 확인');
      // Checking asks for the account deletion that took the job over; the
      // job itself is never retried on its own.
      await tester.tap(find.byKey(const ValueKey('delete-confirm')));
      await tester.pumpAndSettle();
      c.stopWatching();
      expect(service.calls, ['get account-job']);
      expect(find.text('계정 삭제 진행 상황'), findsOneWidget);
      expect(find.text('계정 정보'), findsOneWidget);
      expect(find.text('다시 시도'), findsNothing);
    });

    testWidgets('a partly failed parent shows on the job, without a retry', (
      tester,
    ) async {
      final c =
          RecordDeletionController(
              service: _Queued(),
              targetId: 'record',
              job: absorbedJob(),
            )
            ..parentType = 'account'
            ..parentJob = accountJob(status: 'failed', error: 'storage_error');
      addTearDown(c.dispose);
      await showSheet(tester, c);
      expect(find.text('계정 삭제에서 일부 자료를 삭제하지 못했어요.'), findsOneWidget);
      expect(find.textContaining('계정 삭제에서 남은 단계를 다시 시도하면'), findsOneWidget);
      expect(find.text('계정 삭제 진행 상황'), findsOneWidget);
      expect(find.textContaining('오류 코드'), findsNothing);
      expect(find.text('다시 시도'), findsNothing);
      expect(confirmLabel(tester), '상태 다시 확인');
      expect(c.inProgress, isFalse);
    });

    test('the records list names what took a job over', () async {
      final service = _ListedJobs([
        job(status: 'failed', error: 'storage_error', parent: 'account-job'),
        DeletionJob.fromJson(
          jobJson(
            id: 'account-job',
            type: 'account',
            target: 'user',
            remaining: ['storage', 'database', 'auth'],
          ),
        ),
      ]);
      final controller = RecordController(service);
      addTearDown(controller.dispose);
      await controller.syncDeletionJobs();
      final record = controller.deletions['record']!;
      expect(record.parentType, 'account');
      expect(record.parentJob?.id, 'account-job');
      expect(record.statusLabel, '계정 삭제에 포함됨');
      expect(
        controller.deletions['#account']!.statusLabel,
        contains('삭제 진행 중'),
      );
    });

    test('the records list shows a partly failed parent on the job', () async {
      final service = _ListedJobs([
        absorbedJob(),
        accountJob(status: 'failed', error: 'storage_error'),
      ]);
      final controller = RecordController(service);
      addTearDown(controller.dispose);
      await controller.syncDeletionJobs();
      expect(
        controller.deletions['record']!.statusLabel,
        '계정 삭제에 포함됨 · 일부 삭제 실패',
      );
    });
  });

  group('a job taken over follows the job that took it over', () {
    RecordDeletionController following(_Queued service, DeletionJob job) {
      final c = RecordDeletionController(
        service: service,
        targetId: 'record',
        job: job,
      );
      addTearDown(c.dispose);
      return c;
    }

    test('checking, even as a retry, asks for the parent only', () async {
      final service = _Queued()..answers.add(accountJob);
      final c = following(service, absorbedJob());
      // The sheet never retries it; a direct retry is still only a check.
      expect(await c.execute(retry: true), isFalse);
      expect(service.calls, ['get account-job']);
      expect(c.error, isNull);
      expect(c.job!.status, 'failed');
      expect(c.parentJob?.id, 'account-job');
      // Learned from the parent even when the list had not named it.
      expect(c.parentType, 'account');
      expect(c.statusLabel, '계정 삭제에 포함됨');
      expect(c.inProgress, isTrue);
    });

    test('a partly failed parent is shown and not checked again', () async {
      final service = _Queued()
        ..answers.add(
          () => accountJob(status: 'failed', error: 'storage_error'),
        );
      final c = following(service, absorbedJob());
      await c.execute();
      expect(c.job!.failed, isFalse);
      expect(c.statusLabel, '계정 삭제에 포함됨 · 일부 삭제 실패');
      // Contract: a failed job is not asked for again on its own.
      expect(c.inProgress, isFalse);
    });

    test('the job is asked for once the parent has closed it', () async {
      final service = _Queued()
        ..answers.addAll([
          // `database` is done, so the job was closed in that transaction.
          () => accountJob(remaining: ['auth']),
          () => job(status: 'completed', remaining: [], parent: 'account-job'),
        ]);
      final c = following(service, absorbedJob());
      expect(await c.execute(), isTrue);
      expect(service.calls, ['get account-job', 'get job']);
      expect(c.statusLabel, '삭제 완료');
      expect(c.inProgress, isFalse);
    });

    test('a job moved to the account deletion follows that instead', () async {
      final service = _Queued()
        ..answers.addAll([
          // The partner deletion was itself taken over by the account's.
          () => DeletionJob.fromJson(
            jobJson(
              id: 'persona-job',
              type: 'persona',
              target: 'persona',
              parent: 'account-job',
            ),
          ),
          () => absorbedJob(),
          accountJob,
        ]);
      final c = following(service, absorbedJob(parent: 'persona-job'))
        ..parentType = 'persona';
      await c.execute();
      expect(service.calls, ['get persona-job', 'get job', 'get account-job']);
      expect(c.job!.parentJobId, 'account-job');
      expect(c.parentJob?.id, 'account-job');
      expect(c.statusLabel, '계정 삭제에 포함됨');
    });

    test('a parent that is not a persona or account job is refused', () async {
      final service = _Queued()
        ..answers.add(() => DeletionJob.fromJson(jobJson(id: 'account-job')));
      final c = following(service, absorbedJob());
      expect(await c.execute(), isFalse);
      expect(c.error, contains('삭제 상태를 확인하지 못했어요'));
      expect(c.parentJob, isNull);
    });
  });
}

class _ListedJobs extends PreviewRecordService {
  _ListedJobs(this.jobs);
  final List<DeletionJob> jobs;
  @override
  Future<List<DeletionJob>> deletionJobs() async => jobs;
}

/// Accepts the account deletion, then answers its check as a deleted login.
class _DeletedOnCheck extends DeletionFixture {
  @override
  Future<DeletionJob> deletionJob(String jobId) async {
    checks++;
    throw const BackendFailure(
      BackendFailureKind.unauthenticated,
      code: accountDeletedCode,
    );
  }
}
