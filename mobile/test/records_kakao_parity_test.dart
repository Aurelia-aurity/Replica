import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/records/record_controller.dart';
import 'package:mobile/records/record_models.dart';
import 'package:mobile/records/record_service.dart';
import 'package:mobile/records/text_analysis.dart';

/// The app must judge a KakaoTalk export as the server does. These cases are
/// the server parser's own tests (#128 `backend/tests/test_kakao.py` at
/// 4c144b8), one for one, so the two parsers cannot drift apart silently.

RecordFile _bytes(List<int> data) => RecordFile(
  name: 'kakao.txt',
  sizeBytes: data.length,
  openRead: () => Stream.value(data),
);

Future<TextAnalysis> _analyze(String text) =>
    analyzeTextRecord(_bytes(utf8.encode(text)));

Matcher _refused(TextRefusal reason) =>
    throwsA(isA<TextRefused>().having((e) => e.reason, 'reason', reason));

List<String> _names(TextAnalysis result) => [
  for (final speaker in result.speakers) speaker.name,
];

const _android = '[엄마] [오후 3:12] 밥 먹었니\n[나] [오후 3:13] 응\n[엄마] [오후 3:14] 다행이다\n';
const _dated =
    '2025. 9. 20. 오후 3:12, 엄마 : 밥 먹었니\n'
    '2025. 9. 20. 오후 3:13, 나 : 응\n'
    '2025년 9월 21일 일요일 오전 8:05, 엄마 : 좋은 아침\n';
const _pcHeader = '엄마 님과 카카오톡 대화\n저장한 날짜 : 2026년 11월 23일 오후 6:19\n\n';
const _androidHeader =
    '엄마 님과 카카오톡 대화\n저장한 날짜 : 2025-09-20 15:00:00\n\n'
    '--------------- 2025년 9월 20일 토요일 ---------------\n';

String _lines(Iterable<String> names) =>
    names.map((name) => '[$name] [오후 3:12] 안녕\n').join();

void main() {
  group('matches the server parser', () {
    test('android export counts speakers by message count', () async {
      final result = await _analyze(_android);
      expect(result.kakao, isTrue);
      expect(_names(result), ['엄마', '나']);
      expect(result.messages, 3);
    });

    test('dated export variants are recognized', () async {
      final result = await _analyze(_dated);
      expect(result.kakao, isTrue);
      expect(_names(result), ['엄마', '나']);
      expect(result.messages, 3);
    });

    test('a leading BOM is ignored', () async {
      final result = await analyzeTextRecord(
        _bytes([0xef, 0xbb, 0xbf, ...utf8.encode(_android)]),
      );
      expect(_names(result), ['엄마', '나']);
    });

    test('bytes that are not UTF-8 raise instead of garbling names', () async {
      await expectLater(
        analyzeTextRecord(
          _bytes([...utf8.encode(_android), 0xff, 0xfe, 0x20, 0x62, 0x0a]),
        ),
        throwsA(isA<TextNotUtf8>()),
      );
    });

    test('a name of exactly the limit is a speaker', () async {
      final name = '나' * maxSpeakerName;
      final result = await _analyze(_lines([name, name]));
      expect(result.kakao, isTrue);
      expect(_names(result), [name]);
    });

    test('a speaker name over the limit is rejected, not skipped', () async {
      final long = '가' * (maxSpeakerName + 1), ok = '나' * maxSpeakerName;
      for (final names in [
        [long, long],
        [ok, ok, long],
        [ok, ok, ok, long],
      ]) {
        await expectLater(
          _analyze(_lines(names)),
          _refused(TextRefusal.nameTooLong),
        );
      }
      // Dated exports too.
      await expectLater(
        _analyze(
          '2025. 9. 20. 오후 3:12, $long : 안녕\n2025. 9. 20. 오후 3:13, 나 : 응\n',
        ),
        _refused(TextRefusal.nameTooLong),
      );
    });

    test('characters are counted as the server counts them', () async {
      // An emoji is one character but two UTF-16 code units.
      final name = '😀' * maxSpeakerName;
      final result = await _analyze(_lines([name, name]));
      expect(_names(result), [name]);
    });

    test('a speaker name may contain closing brackets', () async {
      final result = await _analyze(
        '[엄마 [회사]] [오후 3:12] 안녕\n[나] [오후 3:13] 응\n'
        '[엄마 [회사]] [오후 3:14] 밥 먹었니\n[a [b] [c]] [오전 9:00] x\n',
      );
      expect(result.kakao, isTrue);
      expect(result.messages, 4);
      // Most messages first; equal counts keep the order they first appear.
      expect(_names(result), ['엄마 [회사]', '나', 'a [b] [c]']);
    });

    test('the name ends at the first time boundary', () async {
      final result = await _analyze(
        '[엄마] [오후 3:12] 인용 [나] [오후 4:00] 말\n[나] [오후 3:13] 응\n',
      );
      expect(_names(result), ['엄마', '나']);
      expect(result.messages, 2);
    });

    test('the number of distinct speakers is capped', () async {
      final names = [for (var n = 0; n < maxSpeakers; n++) 'u$n'];
      final atLimit = await _analyze(_lines(names));
      expect(atLimit.kakao, isTrue);
      expect(atLimit.speakers, hasLength(maxSpeakers));
      // A name already counted does not count against the limit.
      final repeated = await _analyze(_lines([...names, 'u0', 'u1']));
      expect(repeated.speakers, hasLength(maxSpeakers));
      await expectLater(
        _analyze(_lines([...names, 'u$maxSpeakers'])),
        _refused(TextRefusal.tooManySpeakers),
      );
    });

    test('a PC export with its header and a date line is recognized', () async {
      final result = await _analyze(
        '${_pcHeader}2023년 2월 28일 오후 7:51\n'
        '2023년 2월 28일 오후 7:51, 엄마 : 안녕\n'
        '2023년 2월 28일 오후 7:52, 나 : 응\n'
        '2023년 2월 28일 오후 7:53, 엄마 : 밥 먹었니\n',
      );
      expect(result.kakao, isTrue);
      expect(_names(result), ['엄마', '나']);
      expect(result.messages, 3);
    });

    test('a single-message export with its header is a chat', () async {
      for (final text in [
        '${_pcHeader}2023년 2월 28일 오후 7:51, 엄마 : 안녕\n',
        '$_androidHeader[엄마] [오후 3:12] 안녕\n',
      ]) {
        final result = await _analyze(text);
        expect(result.kakao, isTrue, reason: text);
        expect(_names(result), ['엄마']);
        expect(result.messages, 1);
        // It is a one-speaker chat, so the speaker check applies.
        expect(result.singleSpeaker, isTrue);
      }
    });

    test('a header without any message is rejected', () async {
      await expectLater(
        _analyze('${_pcHeader}2023년 2월 28일 오후 7:51\n'),
        _refused(TextRefusal.noMessages),
      );
    });

    test('one message without the full header is still plain text', () async {
      expect((await _analyze('[엄마] [오후 3:12] 안녕\n')).kakao, isFalse);
      // No `저장한 날짜` line.
      expect(
        (await _analyze('엄마 님과 카카오톡 대화\n2023년 2월 28일 오후 7:51, 엄마 : 안녕\n'))
            .kakao,
        isFalse,
      );
      // No title line.
      expect(
        (await _analyze('일기\n저장한 날짜 : 오늘\n2023년 2월 28일 오후 7:51, 엄마 : 안녕\n'))
            .kakao,
        isFalse,
      );
      // A header outside the first five lines is not looked at.
      expect(
        (await _analyze(
          '${'\n' * 5}${_pcHeader}2023년 2월 28일 오후 7:51, 엄마 : 안녕\n',
        )).kakao,
        isFalse,
      );
    });

    test('text that is blank after decoding is refused', () async {
      for (final data in <List<int>>[
        [],
        [0xef, 0xbb, 0xbf],
        [0xef, 0xbb, 0xbf, 0x20, 0x20, 0x20, 0x0a],
        utf8.encode('　　'),
        utf8.encode(' '),
        [0x20, 0x09, 0x0d, 0x0a],
      ]) {
        await expectLater(
          analyzeTextRecord(_bytes(data)),
          _refused(TextRefusal.blank),
          reason: '$data',
        );
      }
    });

    test('text with any visible character is not blank', () async {
      final result = await analyzeTextRecord(
        _bytes([0xef, 0xbb, 0xbf, ...utf8.encode('\n  x  \n')]),
      );
      expect(result.kakao, isFalse);
    });

    test('a single stray timestamp is not a chat export', () async {
      expect((await _analyze('[엄마] [오후 3:12] 안녕\n그냥 일기 내용\n')).kakao, isFalse);
    });

    test('plain text is not kakao', () async {
      final result = await _analyze('오늘은 날씨가 좋았다.\n산책을 했다.\n');
      expect(result.kakao, isFalse);
      expect(result.speakers, isEmpty);
    });

    test('a one-speaker export is still kakao', () async {
      final result = await _analyze(
        '[엄마] [오후 3:12] 안녕\n[엄마] [오후 3:13] 잘 지내니\n',
      );
      expect(result.kakao, isTrue);
      expect(_names(result), ['엄마']);
    });

    test('speaker names are trimmed and blank names ignored', () async {
      final result = await _analyze('[ 엄마 ] [오후 3:12] a\n[ 엄마 ] [오후 3:13] b\n');
      expect(_names(result), ['엄마']);
    });

    test('only newline, CR and CRLF split lines', () async {
      expect(
        (await _analyze(
          '[엄마] [오후 3:12] a\r[나] [오후 3:13] b\r\n[엄마] [오후 3:14] c\n',
        )).messages,
        3,
      );
      // A line separator (U+2028) does not split a line.
      expect(
        (await _analyze('[엄마] [오후 3:12] a [나] [오후 3:13] b\n[엄마] [오후 3:14] c\n'))
            .messages,
        2,
      );
    });

    test('whitespace is stripped as the server strips it', () async {
      // Python keeps U+FEFF inside a name, and strips U+001F at its ends.
      final result = await _analyze(
        '[\u001f엄마\u001f] [오후 3:12] a\n[﻿엄마] [오후 3:13] b\n',
      );
      expect(_names(result), ['엄마', '﻿엄마']);
    });
  });

  test('stored speakers are compared with the server whitespace rule', () {
    const stored = StoredSpeakers(target: '엄마', provider: '﻿나');
    // Python strips U+001F and spaces around a name...
    expect(stored.matches(' 엄마 ', '﻿나'), isTrue);
    // ...but keeps U+FEFF, which Dart's trim() would remove.
    expect(stored.matches('엄마', '나'), isFalse);
    expect(stored.matches('엄마', null), isFalse);
    expect(const StoredSpeakers(target: '엄마').matches('엄마', null), isTrue);
    expect(sameSpeakerName(null, null), isTrue);
    expect(sameSpeakerName('엄마', null), isFalse);
  });

  group('content the server refuses is stopped before the upload', () {
    for (final (text, says) in [
      ('   \n', '내용이 없는 파일'),
      (_lines(['가' * (maxSpeakerName + 1), '나']), '100자를 넘는'),
      ('${_pcHeader}2023년 2월 28일 오후 7:51\n', '대화 내용이 없어요'),
    ]) {
      test('refused: $says', () async {
        final controller = RecordController(PreviewRecordService());
        addTearDown(controller.dispose);
        controller.select(_bytes(utf8.encode(text)));
        controller.setConsent(true);
        await controller.send();
        expect(controller.analysisError, contains(says));
        expect(controller.textUnreadable, isTrue);
        expect(controller.canUpload, isFalse);
        expect(controller.attempt, isNull);
      });
    }

    test('a one-message export asks for the speaker check', () async {
      final controller = RecordController(PreviewRecordService());
      addTearDown(controller.dispose);
      controller.select(
        _bytes(utf8.encode('$_androidHeader[엄마] [오후 3:12] 안녕\n')),
      );
      controller.setConsent(true);
      await controller.send();
      // Not uploaded as plain text: the lone speaker must be confirmed first.
      expect(controller.singleSpeaker, isTrue);
      expect(controller.canUpload, isFalse);
      expect(controller.attempt, isNull);
      controller.selectTarget('엄마');
      expect(controller.canUpload, isTrue);
    });
  });
}
