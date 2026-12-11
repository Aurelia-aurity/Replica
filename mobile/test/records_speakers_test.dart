import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/records/record_controller.dart';
import 'package:mobile/records/record_models.dart';
import 'package:mobile/records/record_service.dart';
import 'package:mobile/records/record_upload_screen.dart';
import 'package:mobile/records/speaker_choice.dart';
import 'package:mobile/records/text_analysis.dart';

RecordFile _text(String body, {String name = 'kakao.txt'}) {
  final bytes = utf8.encode(body);
  return RecordFile(
    name: name,
    sizeBytes: bytes.length,
    openRead: () => Stream.value(bytes),
  );
}

const _android = '''엄마 님과 카카오톡 대화
저장한 날짜 : 2025-09-20 15:00:00

--------------- 2025년 9월 20일 토요일 ---------------
[엄마] [오후 3:12] 밥은 먹었니?
[나] [오후 3:13] 네 먹었어요
그리고 곧 갈게요
[엄마] [오후 3:14] 조심히 와
엄마님이 들어왔습니다.
''';

const _ios = '''2025. 9. 20. 오후 3:12, 엄마 : 밥은 먹었니?
2025. 9. 20. 오후 3:13, 나 : 네
2025년 9월 20일 오후 3:14, 엄마 : 응
2025-09-20 15:15, 나 : 곧 갈게
''';

const _solo = '''[엄마] [오후 3:12] 밥은 먹었니?
[엄마] [오후 3:13] 조심히 와
''';

void main() {
  group('analyzeTextRecord', () {
    test(
      'reads an Android/PC export and counts messages per speaker',
      () async {
        final result = await analyzeTextRecord(_text(_android));
        expect(result.kakao, isTrue);
        expect(result.label, '카카오톡 대화로 인식됨');
        expect(result.messages, 3);
        expect(
          {for (final s in result.speakers) s.name: s.messages},
          {'엄마': 2, '나': 1},
        );
        // Most active speaker first.
        expect(result.speakers.first.name, '엄마');
        expect(result.needsSpeakerSelection, isTrue);
      },
    );

    test('reads iOS and desktop style timestamps', () async {
      final result = await analyzeTextRecord(_text(_ios));
      expect(
        {for (final s in result.speakers) s.name: s.messages},
        {'엄마': 2, '나': 2},
      );
    });

    test('accepts a byte order mark and rejects broken bytes', () async {
      final bom = await analyzeTextRecord(
        _text('﻿[엄마] [오후 3:12] 안녕\n[나] [오후 3:13] 응'),
      );
      expect(bom.speakers.length, 2);
      RecordFile bytes(List<int> data) => RecordFile(
        name: 'x.txt',
        sizeBytes: data.length,
        openRead: () => Stream.value(data),
      );
      // Broken bytes, as the server would refuse them.
      for (final data in [
        [0xff, 0xfe, 0x41, 0x0a, 0xff],
        // '안녕' saved as CP949 (EUC-KR) instead of UTF-8.
        [0xbe, 0xc8, 0xb3, 0xe7],
        // A file cut in the middle of a character.
        [...utf8.encode('[엄마] [오후 3:12] 안'), 0xeb, 0x85],
      ]) {
        await expectLater(
          analyzeTextRecord(bytes(data)),
          throwsA(isA<TextNotUtf8>()),
          reason: '$data',
        );
      }
      // A character split across two chunks is still read.
      final split = utf8.encode('[엄마] [오후 3:12] 안녕\n[나] [오후 3:13] 응');
      final chunked = RecordFile(
        name: 'x.txt',
        sizeBytes: split.length,
        openRead: () =>
            Stream.fromIterable([split.sublist(0, 20), split.sublist(20)]),
      );
      expect((await analyzeTextRecord(chunked)).speakers.length, 2);
    });

    test('plain text, one stray timestamp and audio are not chats', () async {
      expect(
        (await analyzeTextRecord(_text('오늘은 날이 좋았다.\n일기'))).kakao,
        isFalse,
      );
      expect(
        (await analyzeTextRecord(_text('[엄마] [오후 3:12] 하나뿐'))).kakao,
        isFalse,
      );
      final audio = RecordFile(
        name: 'a.m4a',
        sizeBytes: 3,
        openRead: () => throw StateError('audio is never read'),
      );
      expect((await analyzeTextRecord(audio)).kakao, isFalse);
      expect(TextAnalysis.plain.label, '일반 텍스트');
    });

    test('a one-person chat asks for the speaker but no provider', () async {
      final solo = await analyzeTextRecord(_text(_solo));
      expect(solo.kakao, isTrue);
      expect(solo.singleSpeaker, isTrue);
      expect(solo.needsSpeakerSelection, isTrue);
      expect(solo.needsProviderSelection, isFalse);
      final pair = await analyzeTextRecord(_text(_android));
      expect(pair.singleSpeaker, isFalse);
      expect(pair.needsProviderSelection, isTrue);
      expect(TextAnalysis.plain.needsSpeakerSelection, isFalse);
    });

    test('thousands are grouped', () {
      expect(formatCount(1204), '1,204');
      expect(formatCount(12), '12');
      expect(formatCount(1234567), '1,234,567');
    });
  });

  group('controller speaker selection', () {
    test('upload waits for two different speakers on a chat export', () async {
      final controller = RecordController(PreviewRecordService());
      addTearDown(controller.dispose);
      controller.select(_text(_android));
      expect(controller.analyzing, isTrue);
      controller.setConsent(true);
      await pumpEventQueue();
      expect(controller.analyzing, isFalse);
      expect(controller.needsSpeakers, isTrue);
      expect(controller.canUpload, isFalse);
      controller.selectTarget('엄마');
      expect(controller.canUpload, isFalse);
      // The same person cannot be both.
      controller.selectProvider('엄마');
      expect(controller.providerSpeaker, isNull);
      controller.selectProvider('나');
      expect(controller.canUpload, isTrue);
      await controller.send();
      expect(controller.uploadSucceeded, isTrue);
      final upload = controller.attempt!;
      expect(upload.targetSpeaker, '엄마');
      expect(upload.providerSpeaker, '나');
      // Only included when the policy asks for them.
      expect(
        upload.reservationJson('persona').containsKey('target_speaker'),
        isFalse,
      );
      expect(
        upload.reservationJson(
          'persona',
          includeSpeakers: true,
        )['target_speaker'],
        '엄마',
      );
    });

    test(
      'a one-speaker chat waits for the user to confirm that speaker',
      () async {
        final controller = RecordController(PreviewRecordService());
        addTearDown(controller.dispose);
        controller.select(_text(_solo));
        controller.setConsent(true);
        await pumpEventQueue();
        expect(controller.singleSpeaker, isTrue);
        expect(controller.needsProvider, isFalse);
        // Never confirmed on the user's behalf.
        expect(controller.targetSpeaker, isNull);
        expect(controller.canUpload, isFalse);
        // There is nobody else to name as the provider.
        controller.selectProvider('엄마');
        expect(controller.providerSpeaker, isNull);
        controller.selectTarget('엄마');
        expect(controller.canUpload, isTrue);
        // Picking the only speaker again keeps the confirmation.
        controller.selectTarget('엄마');
        expect(controller.targetSpeaker, '엄마');
        await controller.send();
        expect(controller.uploadSucceeded, isTrue);
        final upload = controller.attempt!;
        expect(upload.targetSpeaker, '엄마');
        expect(upload.providerSpeaker, isNull);
        final body = upload.reservationJson('persona', includeSpeakers: true);
        expect(body['target_speaker'], '엄마');
        expect(body.containsKey('provider_speaker'), isFalse);
      },
    );

    test(
      'consent alone does not upload an unconfirmed one-speaker chat',
      () async {
        final controller = RecordController(PreviewRecordService());
        addTearDown(controller.dispose);
        controller.select(_text(_solo));
        controller.setConsent(true);
        await controller.send();
        expect(controller.uploadSucceeded, isFalse);
        expect(controller.attempt, isNull);
      },
    );

    test('changing from a one-speaker chat clears the confirmation', () async {
      final controller = RecordController(PreviewRecordService());
      addTearDown(controller.dispose);
      controller.select(_text(_solo));
      await pumpEventQueue();
      controller.selectTarget('엄마');
      controller.select(_text(_android, name: 'pair.txt'));
      expect(controller.targetSpeaker, isNull);
      await pumpEventQueue();
      expect(controller.singleSpeaker, isFalse);
      expect(controller.needsProvider, isTrue);
      controller.setConsent(true);
      controller.selectTarget('엄마');
      expect(controller.canUpload, isFalse);
      // In a multi-speaker chat picking again keeps the choice.
      controller.selectTarget('엄마');
      expect(controller.targetSpeaker, '엄마');
      controller.selectProvider('나');
      expect(controller.canUpload, isTrue);
    });

    test('plain text uploads without a speaker step', () async {
      final controller = RecordController(PreviewRecordService());
      addTearDown(controller.dispose);
      controller.select(_text('오늘의 일기', name: 'diary.txt'));
      controller.setConsent(true);
      await controller.send();
      expect(controller.uploadSucceeded, isTrue);
      expect(controller.attempt!.targetSpeaker, isNull);
    });

    test('a file that cannot be read is not uploaded', () async {
      final controller = RecordController(
        PreviewRecordService(),
        analyze: (_) async => throw StateError('unreadable'),
      );
      addTearDown(controller.dispose);
      controller.select(_text('내용'));
      controller.setConsent(true);
      await controller.send();
      expect(controller.analysisError, contains('파일을 읽지 못했어요'));
      expect(controller.textUnreadable, isTrue);
      expect(controller.canUpload, isFalse);
      expect(controller.attempt, isNull);
      expect(controller.uploadSucceeded, isFalse);
    });

    test('text that is not UTF-8 is stopped before the upload', () async {
      final controller = RecordController(PreviewRecordService());
      addTearDown(controller.dispose);
      final cp949 = [0xbe, 0xc8, 0xb3, 0xe7];
      controller.select(
        RecordFile(
          name: 'diary.txt',
          sizeBytes: cp949.length,
          openRead: () => Stream.value(cp949),
        ),
      );
      controller.setConsent(true);
      await controller.send();
      expect(controller.analysisError, contains('UTF-8'));
      expect(controller.canUpload, isFalse);
      // No reservation was made.
      expect(controller.attempt, isNull);
      // Another file starts clean.
      controller.select(_text('오늘의 일기', name: 'ok.txt'));
      await pumpEventQueue();
      expect(controller.analysisError, isNull);
      controller.setConsent(true);
      expect(controller.canUpload, isTrue);
    });

    test(
      'changing the file clears speakers and a late analysis is ignored',
      () async {
        final controller = RecordController(PreviewRecordService());
        addTearDown(controller.dispose);
        controller.select(_text(_android));
        await pumpEventQueue();
        controller.selectTarget('엄마');
        controller.select(_text('일기', name: 'diary.txt'));
        expect(controller.targetSpeaker, isNull);
        expect(controller.analysis, isNull);
        await pumpEventQueue();
        expect(controller.needsSpeakers, isFalse);
        controller.beginSelection();
        expect(controller.analysis, isNull);
      },
    );

    test('names are dropped from memory when local data is cleared', () async {
      final controller = RecordController(PreviewRecordService());
      addTearDown(controller.dispose);
      controller.select(_text(_android));
      await pumpEventQueue();
      controller.selectTarget('엄마');
      controller.clearLocalData();
      expect(controller.analysis, isNull);
      expect(controller.targetSpeaker, isNull);
      expect(controller.selected, isNull);
    });

    test(
      'an analysis finishing after local data is cleared is dropped',
      () async {
        final gate = Completer<void>();
        final controller = RecordController(
          PreviewRecordService(),
          analyze: (file) async {
            await gate.future;
            return analyzeTextRecord(file);
          },
        );
        addTearDown(controller.dispose);
        controller.select(_text(_android));
        expect(controller.analyzing, isTrue);
        controller.clearLocalData();
        gate.complete();
        await pumpEventQueue();
        expect(controller.selected, isNull);
        expect(controller.analysis, isNull);
        expect(controller.analyzing, isFalse);
        expect(controller.needsSpeakers, isFalse);
      },
    );
  });

  testWidgets('SC-04 explains a text that is not UTF-8 and blocks it', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(800, 2000);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    final controller = RecordController(PreviewRecordService());
    addTearDown(controller.dispose);
    final broken = [0xff, 0xfe, 0x41];
    controller.select(
      RecordFile(
        name: 'broken.txt',
        sizeBytes: broken.length,
        openRead: () => Stream.value(broken),
      ),
    );
    await tester.pumpWidget(
      MaterialApp(
        home: RecordUploadScreen(
          controller: controller,
          picker: () async => null,
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(
      find.byKey(const ValueKey('record-text-unreadable')),
      findsOneWidget,
    );
    expect(find.textContaining('UTF-8로 저장된 텍스트 파일만'), findsOneWidget);
    await tester.tap(find.byType(Checkbox));
    await tester.pump();
    expect(
      tester
          .widget<FilledButton>(find.byKey(const ValueKey('record-upload')))
          .onPressed,
      isNull,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('SC-04 shows speakers, counts and blocks the same person', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(800, 2000);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    final controller = RecordController(PreviewRecordService());
    addTearDown(controller.dispose);
    controller.select(_text(_android));
    await tester.pumpWidget(
      MaterialApp(
        home: RecordUploadScreen(
          controller: controller,
          picker: () async => null,
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('카카오톡 대화로 인식됨'), findsOneWidget);
    expect(find.text('누구의 말투를 반영할까요?'), findsOneWidget);
    expect(find.text('이 기록을 제공한 사람은 누구인가요?'), findsOneWidget);
    expect(find.text('메시지 2개'), findsNWidgets(2));
    expect(find.text('메시지 1개'), findsNWidgets(2));
    // Nothing is masked before the record is stored: only what goes to the
    // AI, and not names or addresses (#179).
    expect(find.text(speakerPrivacyNotice), findsOneWidget);
    expect(find.textContaining('저장 전에 가려요'), findsNothing);
    expect(
      tester
          .widget<FilledButton>(find.byKey(const ValueKey('record-upload')))
          .onPressed,
      isNull,
    );
    await tester.tap(find.byKey(const ValueKey('speaker-target-엄마')));
    await tester.pump();
    expect(
      tester
          .widget<InkWell>(find.byKey(const ValueKey('speaker-provider-엄마')))
          .onTap,
      isNull,
    );
    await tester.tap(find.byKey(const ValueKey('speaker-provider-나')));
    await tester.pump();
    await tester.tap(find.byType(Checkbox));
    await tester.pump();
    expect(
      tester
          .widget<FilledButton>(find.byKey(const ValueKey('record-upload')))
          .onPressed,
      isNotNull,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('SC-04 builds a long speaker list lazily in a capped box', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(800, 2000);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    final controller = RecordController(PreviewRecordService());
    addTearDown(controller.dispose);
    // The most speakers an export may name; ties keep file order, so the
    // last one is listed last.
    controller.select(
      _text(
        [for (var n = 0; n < maxSpeakers; n++) '[u$n] [오후 3:12] 안녕\n'].join(),
      ),
    );
    await tester.pumpWidget(
      MaterialApp(
        home: RecordUploadScreen(
          controller: controller,
          picker: () async => null,
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(controller.analysis!.speakers, hasLength(maxSpeakers));

    for (final prefix in ['speaker-target', 'speaker-provider']) {
      final list = find.byKey(ValueKey('$prefix-list'));
      expect(
        tester.getSize(list).height,
        lessThanOrEqualTo(speakerListMaxHeight),
      );
      final built = find.descendant(of: list, matching: find.byType(InkWell));
      expect(built.evaluate().length, lessThan(30));
    }
    // The rest of the form stays on screen, not thousands of rows below.
    expect(find.text('이 기록을 제공한 사람은 누구인가요?'), findsOneWidget);
    expect(find.byType(Checkbox), findsOneWidget);
    expect(find.byKey(const ValueKey('record-upload')), findsOneWidget);

    // The last speaker can still be reached and chosen inside the box.
    final scrollable = find.descendant(
      of: find.byKey(const ValueKey('speaker-target-list')),
      matching: find.byType(Scrollable),
    );
    final position = tester.state<ScrollableState>(scrollable).position;
    // The end is an estimate until the last rows are built, so jump until
    // the position settles on it.
    for (
      var i = 0;
      i < 10 && (position.pixels - position.maxScrollExtent).abs() > 0.5;
      i++
    ) {
      position.jumpTo(position.maxScrollExtent);
      await tester.pump();
    }
    final last = find.byKey(ValueKey('speaker-target-u${maxSpeakers - 1}'));
    expect(last, findsOneWidget);
    expect(find.byKey(const ValueKey('speaker-target-u0')), findsNothing);
    await tester.tap(last);
    await tester.pump();
    expect(controller.targetSpeaker, 'u${maxSpeakers - 1}');
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'SC-04 asks to confirm a lone speaker and locks the provider choice',
    (tester) async {
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(800, 2000);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.view.resetPhysicalSize);
      final controller = RecordController(PreviewRecordService());
      addTearDown(controller.dispose);
      controller.select(_text(_solo));
      await tester.pumpWidget(
        MaterialApp(
          home: RecordUploadScreen(
            controller: controller,
            picker: () async => null,
          ),
        ),
      );
      await tester.pumpAndSettle();
      FilledButton upload() => tester.widget<FilledButton>(
        find.byKey(const ValueKey('record-upload')),
      );
      expect(find.text('누구의 말투를 반영할까요?'), findsOneWidget);
      expect(find.text('이 기록을 제공한 사람은 누구인가요?'), findsOneWidget);
      expect(
        find.byKey(const ValueKey('speaker-single-notice')),
        findsOneWidget,
      );
      expect(find.textContaining('대화 상대일 때만 선택해 주세요'), findsOneWidget);
      expect(find.textContaining('제공자는 고르지 않아요'), findsNothing);
      // The choice is sent, so the "not sent" notice is gone.
      expect(find.textContaining('전송하지 않아요'), findsNothing);
      expect(find.text('메시지 2개'), findsNWidgets(2));
      // The provider area stays visible but cannot be used.
      expect(
        tester
            .widget<InkWell>(find.byKey(const ValueKey('speaker-provider-엄마')))
            .onTap,
        isNull,
      );
      await tester.tap(find.byType(Checkbox));
      await tester.pump();
      // Consent alone is not the speaker confirmation.
      expect(upload().onPressed, isNull);
      await tester.tap(find.byKey(const ValueKey('speaker-target-엄마')));
      await tester.pump();
      expect(controller.targetSpeaker, '엄마');
      expect(upload().onPressed, isNotNull);
      expect(tester.takeException(), isNull);
    },
  );
}
