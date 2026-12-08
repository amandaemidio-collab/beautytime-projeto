"""Páginas públicas de Termos de Uso e Política de Privacidade (LGPD).

O texto completo e canônico está em `docs/termos-de-uso.md` e
`docs/politica-de-privacidade.md`. Estas páginas reproduzem o mesmo conteúdo
na interface, para que os links do rodapé e das telas de cadastro funcionem
no deploy sem depender dos arquivos de documentação.
"""

import reflex as rx

from frontend.theme import (
    CARD_STYLE,
    COLORS,
    MAX_WIDTHS,
    PAGE_SECTION_GAP,
    PAGE_STYLE,
    brand,
)


def _legal_page(title: str, updated: str, sections: list[tuple[str, list[str]]]) -> rx.Component:
    body: list[rx.Component] = [
        rx.heading(title, size={"initial": "6", "sm": "8"}, color=COLORS["text"]),
        rx.text(updated, color=COLORS["muted"], size="2"),
    ]
    for heading, paragraphs in sections:
        body.append(
            rx.heading(heading, size="5", color=COLORS["text"], margin_top="24px")
        )
        for paragraph in paragraphs:
            body.append(
                rx.text(paragraph, color=COLORS["muted"], line_height="1.6")
            )
    body.append(
        rx.link(
            "Voltar para a página inicial",
            href="/",
            color=COLORS["accent_text"],
        )
    )
    return rx.box(
        rx.vstack(
            rx.link(brand(), href="/", underline="none"),
            rx.box(
                rx.vstack(*body, align="stretch", spacing="3", width="100%"),
                style=CARD_STYLE,
            ),
            rx.flex(
                rx.link(
                    "Termos de Uso",
                    href="/termos-de-uso",
                    color=COLORS["accent_text"],
                ),
                rx.text("·", color=COLORS["muted"]),
                rx.link(
                    "Política de Privacidade",
                    href="/politica-de-privacidade",
                    color=COLORS["accent_text"],
                ),
                rx.text("·", color=COLORS["muted"]),
                rx.link(
                    "Excluir minha conta",
                    href="/excluir-conta",
                    color=COLORS["accent_text"],
                ),
                justify="center",
                wrap="wrap",
                gap="3",
                width="100%",
            ),
            align="center",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["client"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def termos_page() -> rx.Component:
    return _legal_page(
        "Termos de Uso",
        "Última atualização: 05/12/2026. Versão 1.0. Este é um modelo inicial: "
        "antes do primeiro cliente pagante, revise com um advogado e preencha "
        "os campos pendentes em docs/termos-de-uso.md.",
        [
            (
                "1. O que é o Talkia Time",
                [
                    "O Talkia Time é uma plataforma web que conecta clientes a salões "
                    "de beleza, barbearias e estúdios. Cada salão tem uma página "
                    "pública de agendamento e um painel administrativo.",
                    "Ao criar uma conta ou usar a plataforma, você concorda com "
                    "estes Termos de Uso e com a nossa Política de Privacidade.",
                ],
            ),
            (
                "2. Quem pode usar",
                [
                    "Cliente: qualquer pessoa maior de 18 anos (ou menor assistido "
                    "pelo responsável legal) que queira agendar serviços. Dono do "
                    "salão: pessoa responsável por um salão. Administrador da "
                    "plataforma: equipe do Talkia Time.",
                    "Cada conta é pessoal e intransferível. Você é responsável por "
                    "manter sua senha em sigilo e por tudo o que for feito com a "
                    "sua conta.",
                ],
            ),
            (
                "3. O que o Talkia Time faz — e o que não faz",
                [
                    "O Talkia Time oferece busca de salões, agendamento online, "
                    "acompanhamento e cancelamento de agendamentos e painéis do "
                    "salão e da plataforma.",
                    "O Talkia Time não é parte do contrato do serviço de beleza: o "
                    "serviço é prestado pelo salão. O Talkia Time não processa "
                    "pagamentos: o pagamento acontece diretamente entre cliente e "
                    "salão, fora da plataforma.",
                ],
            ),
            (
                "4. Agendamentos e cancelamentos",
                [
                    "Os horários exibidos são os horários realmente livres. O "
                    "agendamento é confirmado na tela, com serviço, data, horário, "
                    "salão, profissional, duração e preço.",
                    "Os prazos de remarcação e de cancelamento são definidos "
                    "por cada salão nas configurações da empresa e são "
                    "exibidos no agendamento e em Meus agendamentos. "
                    "Cancelamento dentro do prazo definido pelo salão é "
                    "gratuito. Fora dele, o cancelamento é registrado como "
                    "tardio e pode haver taxa informativa definida pelo "
                    "salão. O Talkia Time não cobra nem processa essa taxa.",
                ],
            ),
            (
                "5. Contas de salão",
                [
                    "O administrador cadastra os dados do salão e é responsável "
                    "por mantê-los atualizados. O salão não pode cadastrar "
                    "serviços ou preços enganosos.",
                    "O Talkia Time pode suspender ou encerrar a conta de um salão "
                    "que viole estes Termos ou a legislação, após aviso.",
                ],
            ),
            (
                "6. Uso aceitável",
                [
                    "É proibido usar a plataforma para fins ilegais, tentar "
                    "acessar dados de outros usuários ou salões, copiar ou "
                    "revender dados da plataforma e tentar burlar as travas de "
                    "segurança ou o isolamento entre salões.",
                ],
            ),
            (
                "7. Disponibilidade e responsabilidade",
                [
                    "O Talkia Time é oferecido 'como está'. Trabalhamos para manter "
                    "a plataforma disponível, mas não garantimos funcionamento "
                    "ininterrupto.",
                    "O Talkia Time não responde pelos serviços prestados pelos "
                    "salões nem por valores pagos diretamente ao salão fora da "
                    "plataforma. Nada aqui limita direitos previstos no Código de "
                    "Defesa do Consumidor ou na LGPD.",
                ],
            ),
            (
                "8. Privacidade e dados pessoais",
                [
                    "O tratamento de dados pessoais é descrito na nossa Política "
                    "de Privacidade, que faz parte destes Termos. Ao criar uma "
                    "conta, você declara que leu a Política e consente com o "
                    "tratamento dos seus dados conforme descrito nela.",
                    "Você pode pedir a exclusão da sua conta e dos seus dados a "
                    "qualquer momento, na própria plataforma ('Excluir minha "
                    "conta').",
                ],
            ),
            (
                "9. Alterações destes Termos",
                [
                    "Podemos atualizar estes Termos para refletir mudanças na "
                    "plataforma ou na lei. Mudanças relevantes serão avisadas na "
                    "plataforma com antecedência mínima de 15 dias.",
                ],
            ),
            (
                "10. Contato e foro",
                [
                    "Dúvidas sobre estes Termos, a plataforma ou os seus dados: "
                    "veja o e-mail de contato e os dados do encarregado em "
                    "docs/termos-de-uso.md (campos a preencher antes do primeiro "
                    "cliente pagante).",
                ],
            ),
        ],
    )


def privacidade_page() -> rx.Component:
    return _legal_page(
        "Política de Privacidade",
        "Última atualização: 05/12/2026. Versão 1.0. Este é um modelo inicial: "
        "antes do primeiro cliente pagante, revise com um advogado e preencha "
        "os campos pendentes em docs/politica-de-privacidade.md.",
        [
            (
                "1. Quem é o controlador",
                [
                    "O Talkia Time é o controlador dos dados pessoais tratados na "
                    "plataforma, nos termos da Lei nº 13.709/2018 (LGPD). Os dados "
                    "da empresa responsável e do encarregado pelo tratamento de "
                    "dados estão em docs/politica-de-privacidade.md (campos a "
                    "preencher).",
                ],
            ),
            (
                "2. Quais dados coletamos",
                [
                    "Coletamos apenas os dados necessários para o agendamento e a "
                    "gestão do salão: nome, e-mail, telefone, senha "
                    "(criptografada), dados do salão, serviços, profissionais, "
                    "horários, agendamentos e registros de uso (log de eventos).",
                    "Não coletamos CPF, endereço residencial, dados de pagamento "
                    "ou dados de saúde. Não vendemos dados pessoais e não usamos "
                    "os seus dados para publicidade de terceiros.",
                ],
            ),
            (
                "3. Para que usamos os seus dados",
                [
                    "Criar e manter a sua conta e permitir o login; viabilizar o "
                    "agendamento e mostrar a sua agenda ao salão; permitir que o "
                    "salão gerencie serviços, profissionais, horários e agenda; "
                    "registrar alterações para segurança e auditoria; e cumprir "
                    "obrigações legais.",
                    "Os dados do salão (nome, serviços, preços, horários e "
                    "endereço público) são exibidos publicamente na página de "
                    "agendamento. Dados pessoais de clientes nunca são exibidos "
                    "publicamente: só o salão do agendamento e a equipe do "
                    "Talkia Time veem os dados daquele agendamento.",
                ],
            ),
            (
                "4. Consentimento",
                [
                    "Ao criar a conta, você marca que leu e concorda com os "
                    "Termos de Uso e com esta Política. Sem esse consentimento, "
                    "o cadastro não é concluído. Registramos a data e a hora do "
                    "consentimento.",
                    "Você pode retirar o consentimento a qualquer momento pedindo "
                    "a exclusão da sua conta. A retirada não afeta os tratamentos "
                    "já feitos.",
                ],
            ),
            (
                "5. Com quem compartilhamos",
                [
                    "Com o salão do seu agendamento (nome e telefone, apenas para "
                    "executar o agendamento); com a equipe do Talkia Time, para "
                    "gestão e suporte; e com fornecedores de infraestrutura (o "
                    "banco de dados e a API ficam no Xano), que só tratam os "
                    "dados para prestar o serviço contratado.",
                    "Não compartilhamos os seus dados com anunciantes nem com "
                    "outros salões.",
                ],
            ),
            (
                "6. Por quanto tempo guardamos",
                [
                    "Conta ativa: enquanto a conta existir. Após a exclusão da "
                    "conta, os dados pessoais são apagados e os agendamentos "
                    "passados são anonimizados (o vínculo com a pessoa é "
                    "removido, mas o registro do agendamento é mantido para o "
                    "histórico do salão). Logs de eventos: até 12 meses.",
                ],
            ),
            (
                "7. Seus direitos",
                [
                    "Nos termos da LGPD (art. 18), você pode confirmar e acessar "
                    "os seus dados, corrigi-los, pedir anonimização, bloqueio ou "
                    "eliminação, pedir portabilidade, pedir a eliminação dos dados "
                    "tratados com base no consentimento, saber com quem "
                    "compartilhamos os seus dados e revogar o consentimento.",
                    "Como exercer: na própria plataforma, em 'Excluir minha "
                    "conta' (/excluir-conta, após o login), para exclusão "
                    "completa; ou pelo e-mail do encarregado, para os demais "
                    "pedidos. Respondemos em até 15 dias.",
                ],
            ),
            (
                "8. Exclusão de conta — o que acontece",
                [
                    "Cliente: os agendamentos futuros são cancelados (os horários "
                    "voltam a ficar livres) e os agendamentos passados são "
                    "anonimizados — o salão continua vendo que houve um "
                    "agendamento, mas sem saber que foi você.",
                    "Administrador do salão: a sua conta pessoal é excluída, mas "
                    "o salão, os serviços, os profissionais e os agendamentos "
                    "são preservados. O salão fica sem administrador até que a "
                    "equipe do Talkia Time indique outra pessoa.",
                    "Seu login deixa de funcionar imediatamente e seus dados "
                    "pessoais são apagados. A exclusão é irreversível.",
                ],
            ),
            (
                "9. Segurança",
                [
                    "Usamos senha criptografada, acesso por token de sessão, "
                    "verificação de permissão no backend a cada requisição e "
                    "isolamento dos dados por salão. Se você suspeitar de acesso "
                    "indevido à sua conta, troque a senha e avise o encarregado "
                    "imediatamente.",
                ],
            ),
            (
                "10. Alterações desta Política",
                [
                    "Podemos atualizar esta Política para refletir mudanças na "
                    "plataforma ou na lei. Mudanças relevantes serão avisadas na "
                    "plataforma com antecedência mínima de 15 dias.",
                ],
            ),
        ],
    )
