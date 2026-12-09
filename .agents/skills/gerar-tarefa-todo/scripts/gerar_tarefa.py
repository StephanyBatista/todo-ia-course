import json

from faker import Faker


# Cada modelo tem um provedor do Faker, um título e três passos relacionados.
MODELOS = (
    (
        "company",
        "Preparar proposta para {alvo}",
        (
            "Levantar os requisitos de {alvo}",
            "Redigir a proposta comercial",
            "Revisar o orçamento da proposta",
        ),
    ),
    (
        "city",
        "Planejar uma visita a {alvo}",
        (
            "Pesquisar opções de transporte para {alvo}",
            "Escolher a hospedagem",
            "Organizar o roteiro da visita",
        ),
    ),
    (
        "first_name",
        "Preparar uma apresentação para {alvo}",
        (
            "Confirmar o tema com {alvo}",
            "Montar os slides",
            "Ensaiar a apresentação",
        ),
    ),
)


def main() -> None:
    faker = Faker("pt_BR")
    provedor, titulo, passos = faker.random_element(MODELOS)
    alvo = faker.format(provedor)
    payload = {
        "title": titulo.format(alvo=alvo),
        "steps": [{"title": passo.format(alvo=alvo)} for passo in passos],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
