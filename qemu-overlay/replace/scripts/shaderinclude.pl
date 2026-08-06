#!/usr/bin/env perl
use strict;
use warnings;

# Este arquivo parte de scripts/shaderinclude.pl do QEMU oficial no commit
# 621da7789083b80d6f1ff1c0fb499334007b4f51. O SHA-256 upstream é
# 15aabb88ff8d749fa2d086fce147b3dc2a230d026f79b4cdd81d352eb086436f.

my $file = shift;
open FILE, "<", $file or die "open $file: $!";
my $name = $file;
$name =~ s|.*/||;
$name =~ s/[-.]/_/g;
print "static GLchar ${name}_src[] =\n";
while (<FILE>) {
    chomp;
    # O Perl do MSYS pode preservar o CR de shaders com CRLF. Esse byte dentro
    # da string C gerada divide o literal e interrompe o build OpenGL Windows.
    s/\r\z//;
    printf "    \"%s\\n\"\n", $_;
}
print "    \"\\n\";\n";
close FILE;
