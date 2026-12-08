import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/auth/preview_auth_service.dart';
import 'package:mobile/chat/chat_screen.dart';
import 'package:mobile/chat/chat_service.dart';
import 'package:mobile/chat/partner_field.dart';
import 'package:mobile/main.dart';
import 'package:mobile/profile/persona_name_screen.dart';
import 'package:mobile/profile/speech_profile_screen.dart';
import 'package:mobile/services/backend_service.dart';

import 'persona_home_test.dart' as home;
import 'persona_test_support.dart';
import 'sc09_test.dart' as sc09;
import 'sc10_test.dart' as sc10;

/// The 422 the server sends before the AI call when a stored partner value
/// is out of range (#179): only `field` tells the name from the address.
BackendFailure refused(String? field, {String code = 'INVALID_INPUT'}) =>
    BackendFailure.fromResponse(
      statusCode: 422,
      body: {
        'error': {
          'code': code,
          'message': '대화 상대의 이름과 호칭을 확인해 주세요.',
          'stage': 'llm',
          'retryable': false,
          'field': field,
        },
      },
    );

const nameNotice =
    "대화 상대 이름을 확인해 주세요. 말투 프로필의 '대화 상대 이름 수정'에서 1~50자로 고칠 수 있어요.";
const addressNotice =
    "나를 부르는 호칭을 확인해 주세요. 말투 프로필의 '나를 부르는 호칭'에서 1~50자로 고치거나 비울 수 있어요.";

/// Answers until [failure] is set, then throws it for every message.
class RefusingChat implements ChatService {
  Object? failure;
  final requests = <String>[];
  @override
  bool get isDemo => true;
  @override
  Future<String> reply(String message) async {
    requests.add(message);
    if (failure != null) throw failure!;
    return '합성 답변';
  }
}

Future<void> send(WidgetTester tester, String text) async {
  await tester.enterText(find.byType(TextField), text);
  await tester.pump();
  await tester.tap(find.byTooltip('메시지 전송'));
  await tester.pumpAndSettle();
}

Future<void> pumpChat(
  WidgetTester tester,
  ChatService service, {
  PartnerFixLauncher? onFixPartner,
}) async {
  await tester.pumpWidget(
    MaterialApp(
      home: ChatScreen(
        service: service,
        conversationName: '합성 상대',
        onFixPartner: onFixPartner,
      ),
    ),
  );
  await tester.pumpAndSettle();
}

void main() {
  group('PartnerField.of', () {
    test('tells the name from the form of address by field', () {
      expect(
        PartnerField.of(refused('display_name')),
        PartnerField.displayName,
      );
      expect(
        PartnerField.of(refused('provider_address')),
        PartnerField.providerAddress,
      );
    });

    test('is null for any other input error', () {
      expect(PartnerField.of(refused('message')), isNull);
      expect(PartnerField.of(refused(null)), isNull);
      expect(
        PartnerField.of(refused('display_name', code: 'AI_FAILED')),
        isNull,
      );
    });
  });

  group('text chat', () {
    testWidgets('a refused name points to SC-13 instead of the message', (
      tester,
    ) async {
      final chat = RefusingChat()..failure = refused('display_name');
      final opened = <PartnerField>[];
      final screen = Completer<void>();
      await pumpChat(
        tester,
        chat,
        onFixPartner: (field) {
          opened.add(field);
          return screen.future;
        },
      );
      await send(tester, '안녕');
      expect(find.text(nameNotice), findsOneWidget);
      expect(find.text('입력한 내용을 확인해 주세요.'), findsNothing);
      // Sending the same message again would be refused the same way.
      expect(find.text('다시 시도'), findsNothing);
      expect(find.byTooltip('다시 보내기'), findsNothing);
      expect(find.text('메시지 수정'), findsOneWidget);

      await tester.tap(find.text('이름 수정'));
      await tester.pump();
      // While the screen is open the button does not open another one.
      await tester.tap(find.text('이름 수정'));
      await tester.pump();
      expect(opened, [PartnerField.displayName]);
      screen.complete();
      await tester.pumpAndSettle();
      final button = tester.widget<TextButton>(
        find.ancestor(
          of: find.text('이름 수정'),
          matching: find.byWidgetPredicate((w) => w is TextButton),
        ),
      );
      expect(button.onPressed, isNotNull);
    });

    testWidgets('a refused form of address points to SC-07', (tester) async {
      final chat = RefusingChat()..failure = refused('provider_address');
      final opened = <PartnerField>[];
      await pumpChat(
        tester,
        chat,
        onFixPartner: (field) async => opened.add(field),
      );
      await send(tester, '안녕');
      expect(find.text(addressNotice), findsOneWidget);
      expect(find.text('이름 수정'), findsNothing);
      await tester.tap(find.text('호칭 수정'));
      await tester.pumpAndSettle();
      expect(opened, [PartnerField.providerAddress]);
    });

    testWidgets('without a screen to open the notice still names the place', (
      tester,
    ) async {
      final chat = RefusingChat()..failure = refused('display_name');
      await pumpChat(tester, chat);
      await send(tester, '안녕');
      expect(find.text(nameNotice), findsOneWidget);
      expect(find.text('이름 수정'), findsNothing);
      expect(find.text('메시지 수정'), findsOneWidget);
    });

    testWidgets('other input errors keep the general notice', (tester) async {
      final chat = RefusingChat()..failure = refused('message');
      await pumpChat(tester, chat, onFixPartner: (_) async {});
      await send(tester, '안녕');
      expect(find.text('입력한 내용을 확인해 주세요.'), findsOneWidget);
      expect(find.text('이름 수정'), findsNothing);
      expect(find.text('호칭 수정'), findsNothing);
    });

    testWidgets('a later failure of another kind drops the fix button', (
      tester,
    ) async {
      final chat = RefusingChat()..failure = refused('display_name');
      await pumpChat(tester, chat, onFixPartner: (_) async {});
      await send(tester, '안녕');
      expect(find.text('이름 수정'), findsOneWidget);
      await tester.tap(find.text('메시지 수정'));
      await tester.pumpAndSettle();
      chat.failure = StateError('offline');
      await tester.tap(find.byTooltip('메시지 전송'));
      await tester.pumpAndSettle();
      expect(find.text('응답을 받지 못했어요.'), findsOneWidget);
      expect(find.text('이름 수정'), findsNothing);
      expect(chat.requests, ['안녕', '안녕']);
    });
  });

  group('voice chat', () {
    Future<void> pumpVoice(
      WidgetTester tester,
      sc10.Sc10Service service,
      sc10.Sc10Recorder recorder,
      List<PartnerField> opened,
    ) async {
      await tester.pumpWidget(
        MaterialApp(
          home: ChatScreen(
            service: service,
            conversationName: '합성 상대',
            initialVoiceMode: true,
            audioPlayer: sc09.Sc09Player(),
            voiceRecorder: recorder,
            voiceAudioPlayer: sc10.Sc10Player(),
            onFixPartner: (field) async => opened.add(field),
          ),
        ),
      );
      await tester.pumpAndSettle();
    }

    testWidgets('a refused name points to SC-13 and offers no resend', (
      tester,
    ) async {
      final service = sc10.Sc10Service()..failure = refused('display_name');
      final recorder = sc10.Sc10Recorder();
      final opened = <PartnerField>[];
      await pumpVoice(tester, service, recorder, opened);
      await sc10.startRecording(tester);
      await sc10.finishRecording(tester);
      expect(find.text(nameNotice), findsOneWidget);
      expect(find.text('같은 녹음 다시 전송'), findsNothing);
      await tester.ensureVisible(find.text('이름 수정'));
      await tester.tap(find.text('이름 수정'));
      await tester.pumpAndSettle();
      expect(opened, [PartnerField.displayName]);
    });

    testWidgets('a refused form of address points to SC-07 until the next '
        'recording', (tester) async {
      final service = sc10.Sc10Service()..failure = refused('provider_address');
      final recorder = sc10.Sc10Recorder();
      final opened = <PartnerField>[];
      await pumpVoice(tester, service, recorder, opened);
      await sc10.startRecording(tester);
      await sc10.finishRecording(tester);
      expect(find.text(addressNotice), findsOneWidget);
      await tester.ensureVisible(find.text('호칭 수정'));
      await tester.tap(find.text('호칭 수정'));
      await tester.pumpAndSettle();
      expect(opened, [PartnerField.providerAddress]);
      await sc10.startRecording(tester);
      expect(find.text(addressNotice), findsNothing);
      expect(find.text('호칭 수정'), findsNothing);
    });
  });

  group('from the app', () {
    Future<RefusingChat> pumpRefusingApp(WidgetTester tester) async {
      final auth = PreviewAuthService();
      addTearDown(auth.dispose);
      await auth.signIn(
        PreviewAuthService.emails.first,
        PreviewAuthService.password,
      );
      final chat = RefusingChat();
      await tester.pumpWidget(
        ReplicaApp(
          authService: auth,
          chatService: chat,
          personaServiceFactory: () => FakePersonaService(),
        ),
      );
      await tester.pumpAndSettle();
      return chat;
    }

    Future<void> startTextChat(WidgetTester tester) async {
      await tester.tap(find.text('텍스트로 대화'));
      await tester.pumpAndSettle();
      await home.acceptDisclosure(tester);
    }

    testWidgets('the name button opens SC-13 and the chat takes the new name', (
      tester,
    ) async {
      final chat = await pumpRefusingApp(tester);
      await nameFirstPartner(tester, '할머니');
      await startTextChat(tester);
      chat.failure = refused('display_name');
      await send(tester, '안녕');
      await tester.tap(find.text('이름 수정'));
      await tester.pumpAndSettle();
      expect(find.byType(PersonaNameScreen), findsOneWidget);
      await tester.enterText(find.byType(TextField), '외할머니');
      await tester.pump();
      await tester.tap(find.widgetWithText(FilledButton, '저장'));
      await tester.pumpAndSettle();
      expect(find.byType(PersonaNameScreen), findsNothing);
      expect(home.titleIn(ChatScreen, '외할머니'), findsOneWidget);
      expect(home.titleIn(ChatScreen, '할머니'), findsNothing);

      // Fixed: the message can be sent again from the input.
      chat.failure = null;
      await tester.tap(find.text('메시지 수정'));
      await tester.pumpAndSettle();
      await tester.tap(find.byTooltip('메시지 전송'));
      await tester.pumpAndSettle();
      expect(find.text('합성 답변'), findsOneWidget);
    });

    testWidgets('the address button opens SC-07 and comes back to the chat', (
      tester,
    ) async {
      final chat = await pumpRefusingApp(tester);
      await nameFirstPartner(tester, '할머니');
      await startTextChat(tester);
      chat.failure = refused('provider_address');
      await send(tester, '안녕');
      await tester.tap(find.text('호칭 수정'));
      await tester.pumpAndSettle();
      expect(find.byType(SpeechProfileScreen), findsOneWidget);
      await tester.pageBack();
      await tester.pumpAndSettle();
      expect(find.byType(SpeechProfileScreen), findsNothing);
      expect(home.titleIn(ChatScreen, '할머니'), findsOneWidget);
      expect(find.text(addressNotice), findsOneWidget);
    });

    testWidgets('a chat from the conversations tab offers the same button', (
      tester,
    ) async {
      final chat = await pumpRefusingApp(tester);
      await nameFirstPartner(tester, '할머니');
      await tester.tap(find.text('전체 보기'));
      await tester.pumpAndSettle();
      await tester.tap(
        find.descendant(of: find.byType(AppBar), matching: find.text('새 대화')),
      );
      await tester.pumpAndSettle();
      await startTextChat(tester);
      chat.failure = refused('display_name');
      await send(tester, '안녕');
      await tester.tap(find.text('이름 수정'));
      await tester.pumpAndSettle();
      expect(find.byType(PersonaNameScreen), findsOneWidget);
    });
  });
}
