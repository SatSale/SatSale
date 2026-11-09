import html
import requests
import logging

paynym_site = "https://paynym.is/"


def get_paynym(nym):
    if nym is None:
        return None

    try:
        r = requests.get(paynym_site + nym, timeout=10)
    except requests.RequestException as e:
        logging.error("Failed to fetch paynym: {}".format(e))
        return None

    if r.status_code != 200 or '<span class="paycode">' not in r.text:
        logging.error(
            "Unexpected response from paynym site (status {}).".format(
                r.status_code
            )
        )
        return None

    nym_html = r.text
    nym_html = nym_html.split('<span class="paycode">')[1].split("</span>")[0]
    return nym_html


def insert_paynym_html(nym):
    donate_file = "templates/donate.html"
    with open(donate_file, "r") as f:
        donate_html = f.read()

    if 'class="paynym"' in donate_html:
        logging.info("Found existing paynym HTML in donate.html.")
        return

    payment_code = get_paynym(nym)
    if payment_code is None:
        logging.error("Could not retrieve paynym payment code; skipping.")
        return

    safe_payment_code = html.escape(payment_code)
    avatar_url = paynym_site + "{}/avatar".format(safe_payment_code)
    codeimage_url = paynym_site + "{}/codeimage".format(safe_payment_code)

    logging.info("Fetching paynym images...")

    try:
        avatar_r = requests.get(avatar_url, timeout=10)
        codeimage_r = requests.get(codeimage_url, timeout=10)
    except requests.RequestException as e:
        logging.error("Failed to fetch paynym images: {}".format(e))
        return

    if avatar_r.status_code != 200 or codeimage_r.status_code != 200:
        logging.error("Unexpected response fetching paynym images.")
        return

    with open("static/avatar.png", "wb") as f:
        f.write(avatar_r.content)

    with open("static/codeimage.png", "wb") as f:
        f.write(codeimage_r.content)

    safe_nym = html.escape(nym)

    css_html = """
    <style>
        .imageInn img {
            border-radius:50px;
            position: relative;
        }

        .paynym {
            position: relative;
            float: left;
        }

        .hoverImg {
            position: absolute;
            left: 0px;
            top: 0px;
            visibility: hidden;
            object-fit: cover;
        }

        .paynym-qr {
            transition: transform .2s;
            box-shadow: 0 8px 20px 0 rgba(0,0,0,0.45);
            cursor: pointer;
        }

        .paynym:hover .hoverImg {
            visibility: visible;
            -ms-transform: scale(2.5);
            -webkit-transform: scale(2.5);
            transform: scale(3) translate(33px, 0px);
        }
    </style>
    """

    nym_html = (
        """
    <div class="paynym">
        <div class="imageInn">
            <img width="100px" style="border-radius:50px;" src="{{ url_for('static', filename='avatar.png') }}">
        </div>
        <div class="hoverImg">
            <a id="paynymQrClick" target="_blank" href="{{ url_for('static', filename='codeimage.png') }}">
                <img id="paynymQrImage" class="paynym-qr" width="100px" src="{{ url_for('static', filename='codeimage.png') }}">
            </a>
        </div>
        """
        + """
        <small style="vertical-align:middle"><a href="{}" target="_blank">{}</a></small>
        """.format(
            html.escape(paynym_site + nym), safe_nym
        )
        + """
    </div>
    <br>
    """
    )

    modified_html = donate_html.replace("</head>", css_html + "\n</head>")
    modified_html = modified_html.replace(
        '<div id="paymentForm">', nym_html + '\n\t<div id="paymentForm">'
    )

    with open(donate_file, "w") as f:
        f.write(modified_html)

    logging.info("Wrote donate.html with paynym tags")

    return
