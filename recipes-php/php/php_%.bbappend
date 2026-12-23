# php-fpm: Der Pool [www] laeuft weiter als Benutzer nobody, aber mit der
# Gruppe idu2-mvb statt nobody. So darf PHP - die Applikation unter /icn/ -
# den Steuersocket von idu2-mvb benutzen (/run/idu2-mvb.sock, 0660
# root:idu2-mvb), etwa fuer die DDS-Abfrage direkt aus PHP; idu2-mvb laesst
# die Verbindung zu, weil die Gruppe des Prozesses stimmt (SO_PEERCRED).
#
# Das Recht hat jedes PHP-Skript dieses Pools (Applikation, phpMyAdmin,
# /var/www). Werte auf den Zugbus legen kann PHP ohnehin schon ueber die
# Datenbank (icn_datafields.Value, Senden aus der Datenbank).
#
# Die Gruppe legt auch idu2-mvb an; hier noch einmal, damit php-fpm nie an
# einer fehlenden Gruppe scheitert (useradd uebergeht eine vorhandene).
inherit useradd
USERADD_PACKAGES:class-target = "${PN}-fpm"
GROUPADD_PARAM:${PN}-fpm = "--system idu2-mvb"

do_install:append:class-target() {
    sed -i -e 's/^;group = nobody$/group = idu2-mvb/' ${D}${sysconfdir}/php-fpm.conf
    grep -qx 'group = idu2-mvb' ${D}${sysconfdir}/php-fpm.conf \
        || bbfatal "php-fpm.conf: Zeile ';group = nobody' nicht gefunden"
}
